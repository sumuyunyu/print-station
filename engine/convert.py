# -*- coding: utf-8 -*-
"""文档 → 页面位图。

路径：Office 文档先由 Word/Excel/PowerPoint（优先 Office 16，降级 WPS）导出 PDF，
PDF 用 pypdfium2 以指定 DPI 渲染成 PIL 图像；图片直接读取。
统一成 PIL 图像后交给 printing.py 走 GDI 打印。
"""
import hashlib
import os
import shutil
import time

from PIL import Image, ImageOps

try:
    import pypdfium2 as pdfium
except Exception:  # pragma: no cover
    pdfium = None

WORD_EXT = {".doc", ".docx", ".docm", ".dot", ".dotx", ".rtf", ".odt", ".wps", ".wpt"}
EXCEL_EXT = {".xls", ".xlsx", ".xlsm", ".xlsb", ".xlt", ".xltx", ".ods", ".et"}
PPT_EXT = {".ppt", ".pptx", ".pptm", ".pps", ".ppsx", ".pot", ".potx", ".odp", ".dps"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".gif", ".webp"}
PDF_EXT = {".pdf"}

SUPPORTED = PDF_EXT | WORD_EXT | EXCEL_EXT | PPT_EXT | IMG_EXT

MAX_PIXELS = 42_000_000  # 单页位图上限，防止超大图纸把内存打爆

QUALITY_DPI = {"normal": 200, "high": 300, "best": 400}


def is_supported(path):
    return os.path.splitext(path)[1].lower() in SUPPORTED


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in PDF_EXT:
        return "pdf"
    if ext in WORD_EXT:
        return "word"
    if ext in EXCEL_EXT:
        return "excel"
    if ext in PPT_EXT:
        return "ppt"
    if ext in IMG_EXT:
        return "image"
    return "unknown"


# --------------------------------------------------------------------------
# Office COM → PDF
# --------------------------------------------------------------------------
class OfficeError(RuntimeError):
    pass


class Converter(object):
    """持有一组独立 Office 进程，批量转换时复用，避免每份文件都启停一次。"""

    PROGIDS = {
        "word": (("Word.Application", "KWPS.Application"), 16),
        "excel": (("Excel.Application", "KET.Application"), 12),
        "ppt": (("PowerPoint.Application", "KWPP.Application"), 99),
    }

    def __init__(self):
        self._apps = {}
        self._which = {}
        self._used = False

    def probe(self):
        """探测 Office/WPS 是否可用（会真的起一个 Word 实例，探测完请 quit_all）。"""
        try:
            return self._app("word") is not None
        except Exception:
            return False

    def _app(self, kind):
        app = self._apps.get(kind)
        if app is not None:
            return app
        import win32com.client as com
        last = None
        for progid in self.PROGIDS[kind][0]:
            try:
                app = com.DispatchEx(progid)
            except Exception as exc:
                last = exc
                continue
            try:
                if kind != "ppt":
                    app.Visible = False
                app.DisplayAlerts = 0
            except Exception:
                pass
            self._apps[kind] = app
            self._which[kind] = progid
            self._used = True
            return app
        raise OfficeError("无法启动 %s 应用（Office/WPS 均不可用）: %s" % (kind, last))

    # ---- 各类转换 ----
    def _word_pdf(self, src, out):
        app = self._app("word")
        doc = app.Documents.Open(
            FileName=src, ConfirmConversions=False, ReadOnly=True,
            AddToRecentFiles=False, Revert=False, Visible=False)
        try:
            doc.ExportAsFixedFormat(
                OutputFileName=out, ExportFormat=17, OpenAfterExport=False,
                OptimizeFor=1, Range=0, Item=0, IncludeDocProps=False,
                KeepIRM=True, CreateBookmarks=0, DocStructureTags=True,
                BitmapMissingFonts=True, UseISO19005_1=False)
        finally:
            try:
                doc.Close(SaveChanges=0)
            except Exception:
                pass

    def _excel_pdf(self, src, out):
        app = self._app("excel")
        wb = app.Workbooks.Open(
            Filename=src, ReadOnly=True, UpdateLinks=0, AddToMru=False,
            IgnoreReadOnlyRecommended=True)
        try:
            try:
                wb.ExportAsFixedFormat(0, out, 0, False, False)
            except Exception:
                # 部分 WPS/旧版本只接受位置参数里的缺省值
                wb.ExportAsFixedFormat(Type=0, Filename=out)
        finally:
            try:
                wb.Close(SaveChanges=False)
            except Exception:
                pass

    def _ppt_pdf(self, src, out):
        app = self._app("ppt")
        pres = None
        for with_window in (False, True):
            try:
                pres = app.Presentations.Open(src, True, False, with_window)
                break
            except Exception as exc:
                if with_window:
                    raise OfficeError("打开演示文稿失败: %s" % exc)
        try:
            pres.SaveAs(out, 32)  # ppSaveAsPDF
        finally:
            try:
                pres.Close()
            except Exception:
                pass

    def to_pdf(self, src, out):
        # COM 不接受相对路径，也不认正斜杠混用，统一成绝对路径
        src = os.path.abspath(src)
        out = os.path.abspath(out)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        if os.path.exists(out):
            try:
                os.remove(out)
            except Exception:
                pass
        kind = kind_of(src)
        if kind == "word":
            self._word_pdf(src, out)
        elif kind == "excel":
            self._excel_pdf(src, out)
        elif kind == "ppt":
            self._ppt_pdf(src, out)
        else:
            raise OfficeError("不支持转换: %s" % src)
        if not os.path.exists(out) or os.path.getsize(out) == 0:
            raise OfficeError("导出 PDF 失败（文件为空）: %s" % os.path.basename(src))
        return out

    def quit_all(self):
        for kind, app in list(self._apps.items()):
            try:
                if kind == "ppt":
                    app.Quit()
                else:
                    app.Quit()
            except Exception:
                pass
        self._apps.clear()
        self._which.clear()


class PdfCache(object):
    """Office → PDF 的磁盘缓存，key = 路径+大小+修改时间。"""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self.converter = Converter()

    def _key(self, src):
        try:
            st = os.stat(src)
            raw = "%s|%d|%d" % (os.path.abspath(src).lower(), st.st_size, int(st.st_mtime))
        except Exception:
            raw = os.path.abspath(src).lower()
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def get_pdf(self, src, on_log=None):
        kind = kind_of(src)
        if kind == "pdf":
            return src
        if kind == "image":
            return None
        out = os.path.join(self.root, self._key(src) + ".pdf")
        if os.path.exists(out) and os.path.getsize(out) > 0:
            return out
        if on_log:
            on_log("转换 %s → PDF" % os.path.basename(src))
        try:
            self.converter.to_pdf(src, out)
        except Exception:
            if os.path.exists(out):
                try:
                    os.remove(out)
                except Exception:
                    pass
            raise
        return out

    def purge(self, older_days=14):
        cutoff = time.time() - older_days * 86400
        try:
            for name in os.listdir(self.root):
                p = os.path.join(self.root, name)
                if os.path.isfile(p) and os.path.getmtime(p) < cutoff:
                    try:
                        os.remove(p)
                    except Exception:
                        pass
        except Exception:
            pass


# --------------------------------------------------------------------------
# 页面位图
# --------------------------------------------------------------------------
def _limit_scale(page_w_pt, page_h_pt, base_scale):
    if page_w_pt <= 0 or page_h_pt <= 0:
        return base_scale
    area = (page_w_pt * base_scale) * (page_h_pt * base_scale)
    if area <= MAX_PIXELS:
        return base_scale
    import math
    return base_scale * math.sqrt(MAX_PIXELS / area)


def iter_pdf_pages(pdf_path, dpi=300, first_page=None, max_pages=None):
    """逐页渲染 PDF，yield (PIL.Image, 标签)。"""
    if pdfium is None:
        raise RuntimeError("pypdfium2 未安装，无法渲染 PDF")
    doc = pdfium.PdfDocument(pdf_path)
    try:
        total = len(doc)
        base_scale = float(dpi) / 72.0
        start = 0 if first_page is None else max(0, first_page - 1)
        end = total if max_pages is None else min(total, start + max_pages)
        for i in range(start, end):
            page = doc[i]
            try:
                w_pt, h_pt = page.get_size()
            except Exception:
                w_pt, h_pt = 595.0, 842.0
            scale = _limit_scale(abs(w_pt), abs(h_pt), base_scale)
            bitmap = page.render(scale=scale)
            img = bitmap.to_pil()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            yield img, "第 %d 页 / 共 %d 页" % (i + 1, total)
            del bitmap, page, img
    finally:
        try:
            doc.close()
        except Exception:
            pass


def iter_image_pages(img_path, dpi=300):
    """图片逐页（支持多页 TIFF）。"""
    with Image.open(img_path) as im:
        n = getattr(im, "n_frames", 1)
        for i in range(n):
            if n > 1:
                im.seek(i)
            frame = im.convert("RGB")
            frame = ImageOps.exif_transpose(frame)
            yield frame, "第 %d 页 / 共 %d 页" % (i + 1, n) if n > 1 else os.path.basename(img_path)


def make_page_factory(src, pdf_cache, dpi=300, on_log=None):
    """返回可重复调用的页迭代器工厂（打印多份时需要重新生成）。"""
    kind = kind_of(src)

    def factory():
        if kind == "image":
            return iter_image_pages(src, dpi)
        pdf = pdf_cache.get_pdf(src, on_log=on_log)
        return iter_pdf_pages(pdf, dpi)

    return factory


def count_pages(src, pdf_cache):
    """快速页数：PDF 直读，Office 需先转 PDF（会走缓存），图片为 1。"""
    kind = kind_of(src)
    if kind == "image":
        try:
            with Image.open(src) as im:
                return getattr(im, "n_frames", 1)
        except Exception:
            return 1
    if kind == "pdf":
        if pdfium is None:
            return 0
        try:
            doc = pdfium.PdfDocument(src)
            try:
                return len(doc)
            finally:
                doc.close()
        except Exception:
            return 0
    try:
        pdf = pdf_cache.get_pdf(src)
        doc = pdfium.PdfDocument(pdf)
        try:
            return len(doc)
        finally:
            doc.close()
    except Exception:
        return 0
