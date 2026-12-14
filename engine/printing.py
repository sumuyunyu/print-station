# -*- coding: utf-8 -*-
"""GDI 光栅打印：把 PIL 图像逐页送到打印机 DC。

所有预设参数（纸张/方向/双面/彩色/份数）通过 DEVMODE 交给驱动执行，
所以和用 Word/Adobe 打印出来的效果一致，只是页面内容以光栅位图送入。
"""
import io

import win32con
import win32gui
import win32print
import win32ui
from PIL import Image, ImageWin

from . import devmode as dmmod


class Cancelled(Exception):
    pass


def _hdc_size(caps):
    """返回可打印区像素尺寸，做极小的安全收缩避免驱动裁边。"""
    w = caps.get("printW") or caps.get("physW") or 2480
    h = caps.get("printH") or caps.get("physH") or 3508
    return w, h


class PrintSession(object):
    """一次打印任务的打印机 DC 会话。"""

    def __init__(self, printer, preset, dry_run=False):
        self.printer = printer
        self.preset = preset
        self.dry_run = dry_run
        self.hdc = None
        self.dc = None
        self.caps = {}
        self.device_copies = 1
        self.loop_count = 1
        self._opened = False

    # ---- 上下文管理 ----
    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def open(self):
        if self._opened:
            return
        # 先判断份数策略，再构造 DEVMODE（避免驱动多份 + 软件循环重复叠加）
        n = max(1, int(self.preset.get("copies") or 1))
        can = None
        try:
            h = win32print.OpenPrinter(self.printer)
            try:
                info = win32print.GetPrinter(h, 2)
                can = win32print.DeviceCapabilities(
                    self.printer, info.get("pPortName", ""), dmmod.DC_COPIES, info.get("pDevMode"))
            finally:
                win32print.ClosePrinter(h)
        except Exception:
            can = None
        if self.dry_run or not can or can <= 1:
            self.device_copies = 1
            self.loop_count = 1 if self.dry_run else n
        else:
            self.device_copies = n
            self.loop_count = 1

        preset = dict(self.preset)
        preset["copies"] = self.device_copies
        dm = dmmod.build_devmode(self.printer, preset)
        if dm is None:
            raise RuntimeError("无法读取打印机 %s 的配置(DEVMODE)" % self.printer)
        self.hdc = win32gui.CreateDC("WINSPOOL", self.printer, dm)
        if not self.hdc:
            raise RuntimeError("创建打印机 DC 失败: %s" % self.printer)
        self.dc = win32ui.CreateDCFromHandle(self.hdc)
        self.caps = {
            "dpiX": dmmod.get_device_caps(self.hdc, dmmod.LOGPIXELSX) or 300,
            "dpiY": dmmod.get_device_caps(self.hdc, dmmod.LOGPIXELSY) or 300,
            "printW": dmmod.get_device_caps(self.hdc, dmmod.HORZRES),
            "printH": dmmod.get_device_caps(self.hdc, dmmod.VERTRES),
            "physW": dmmod.get_device_caps(self.hdc, dmmod.PHYSICALWIDTH),
            "physH": dmmod.get_device_caps(self.hdc, dmmod.PHYSICALHEIGHT),
            "offX": dmmod.get_device_caps(self.hdc, dmmod.PHYSICALOFFSETX),
            "offY": dmmod.get_device_caps(self.hdc, dmmod.PHYSICALOFFSETY),
        }
        if not self.caps["printW"] or not self.caps["printH"]:
            self.caps["printW"] = self.caps["physW"]
            self.caps["printH"] = self.caps["physH"]
        self._opened = True

    def close(self):
        if not self._opened:
            return
        try:
            if self.dc is not None:
                self.dc.DeleteDC()
        except Exception:
            pass
        self.dc = None
        self.hdc = None
        self._opened = False

    # ---- 作业与页面 ----
    def begin_doc(self, name):
        if self.dry_run:
            return
        self.dc.StartDoc(name or "Print Station")

    def end_doc(self):
        if self.dry_run:
            return
        self.dc.EndDoc()

    def abort_doc(self):
        if self.dry_run:
            return
        try:
            self.dc.AbortDoc()
        except Exception:
            pass

    def draw_page(self, img, fit=True):
        """在物理纸张上居中绘制一页。"""
        if img.mode not in ("1", "L", "RGB"):
            img = img.convert("RGB")
        pw, ph = _hdc_size(self.caps)
        iw, ih = img.size
        if fit:
            ratio = min(float(pw) / max(1, iw), float(ph) / max(1, ih))
            # 略微收一点，避免驱动把最后几行裁掉
            ratio *= 0.997
        else:
            ratio = 1.0
        tw = max(1, int(round(iw * ratio)))
        th = max(1, int(round(ih * ratio)))
        # 目标尺寸远小于原图时先降采样，减轻驱动负担
        if tw < iw * 0.9 or th < ih * 0.9:
            img = img.resize((tw, th), Image.LANCZOS)
        x = (pw - tw) // 2
        y = (ph - th) // 2
        if self.dry_run:
            return (x, y, tw, th)
        self.dc.StartPage()
        try:
            self.dc.SetStretchBltMode(win32con.HALFTONE)
            self.dc.SetBrushOrg(0, 0)
        except Exception:
            pass
        dib = ImageWin.Dib(img)
        dib.draw(self.dc.GetHandleOutput(), (x, y, x + tw, y + th))
        self.dc.EndPage()
        return (x, y, tw, th)

    def page_pixels(self):
        pw, ph = _hdc_size(self.caps)
        return pw, ph


def run_job(printer, preset, page_factory, job_name, on_page=None, cancel=None, dry_run=False):
    """执行一个文件（一份或多份）的打印。

    page_factory: 无参函数，返回 (PIL 图像, 说明) 的迭代器；多份时会再调用一次。
    on_page: 每打印完一页的回调 on_page(index, total_or_None, label)
    cancel: 无参函数，返回 True 则中止

    方向为 auto 时逐页按长短边决定：内容比高宽（横）就用横向纸，否则纵向；
    方向一变就换一张 DC 重新开文档，所以一份文件里横竖页混排也能各走各的。
    """
    auto = (preset.get("orientation") or "portrait") == "auto"
    pages_done = 0
    caps = {}

    if not auto:
        with PrintSession(printer, preset, dry_run=dry_run) as sess:
            caps = sess.caps
            try:
                for k in range(sess.loop_count):
                    if cancel and cancel():
                        raise Cancelled()
                    name = job_name if sess.loop_count == 1 else "%s  [%d/%d]" % (job_name, k + 1, sess.loop_count)
                    sess.begin_doc(name)
                    try:
                        for idx, (img, label) in enumerate(page_factory()):
                            if cancel and cancel():
                                try:
                                    sess.abort_doc()
                                except Exception:
                                    pass
                                raise Cancelled()
                            sess.draw_page(img, fit=preset.get("fit", "fit") == "fit")
                            pages_done += 1
                            if on_page:
                                on_page(pages_done, None, label)
                    finally:
                        if not (cancel and cancel()):
                            sess.end_doc()
            except Cancelled:
                raise
        return pages_done, caps

    # ---- 自动方向 ----
    probe_preset = dict(preset)
    probe_preset["orientation"] = "portrait"
    probe = PrintSession(printer, probe_preset, dry_run=dry_run)
    probe.open()
    loops = probe.loop_count
    dev_copies = probe.device_copies
    caps = probe.caps
    probe.close()

    cur = {"sess": None, "orient": "", "done": False}

    def ensure_session(img, name):
        want = "landscape" if img.size[0] > img.size[1] else "portrait"
        if cur["sess"] is not None and cur["orient"] == want:
            return cur["sess"]
        if cur["sess"] is not None:
            try:
                if not cur["done"]:
                    cur["sess"].end_doc()
            except Exception:
                pass
            cur["sess"].close()
        p = dict(preset)
        p["orientation"] = want
        p["copies"] = dev_copies
        sess = PrintSession(printer, p, dry_run=dry_run)
        sess.open()
        sess.begin_doc(name)
        cur["sess"] = sess
        cur["orient"] = want
        cur["done"] = False
        nonlocal caps
        caps = sess.caps
        return sess

    try:
        for k in range(loops):
            if cancel and cancel():
                raise Cancelled()
            name = job_name if loops == 1 else "%s  [%d/%d]" % (job_name, k + 1, loops)
            for idx, (img, label) in enumerate(page_factory()):
                if cancel and cancel():
                    if cur["sess"] is not None:
                        try:
                            cur["sess"].abort_doc()
                        except Exception:
                            pass
                    raise Cancelled()
                sess = ensure_session(img, name)
                sess.draw_page(img, fit=preset.get("fit", "fit") == "fit")
                pages_done += 1
                if on_page:
                    on_page(pages_done, None, label)
    finally:
        sess = cur["sess"]
        if sess is not None:
            if not (cancel and cancel()):
                try:
                    sess.end_doc()
                except Exception:
                    pass
            sess.close()
    return pages_done, caps


PORT_TO_PAPER_MM = {
    "A4": (210.0, 297.0), "A3": (297.0, 420.0), "A5": (148.0, 210.0),
    "B4": (250.0, 353.0), "B5": (182.0, 257.0), "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6), "Folio(16K)": (210.0, 330.0), "Tabloid(11x17)": (279.4, 431.8),
}

_PAPER_CACHE = {}


def paper_geometry(printer, preset):
    """按 (打印机, 纸张, 方向) 缓存可打印区尺寸。

    首次需要 CreateDC（连网络/WSD 打印机可能要几秒），之后直接命中。
    """
    key = (printer, preset.get("paper") or "A4", preset.get("orientation") or "portrait")
    if key in _PAPER_CACHE:
        return dict(_PAPER_CACHE[key])

    caps = None
    hdc = None
    try:
        dm = dmmod.build_devmode(printer, preset)
        if dm is not None:
            hdc = win32gui.CreateDC("WINSPOOL", printer, dm)
            caps = {
                "printW": dmmod.get_device_caps(hdc, dmmod.HORZRES),
                "printH": dmmod.get_device_caps(hdc, dmmod.VERTRES),
                "physW": dmmod.get_device_caps(hdc, dmmod.PHYSICALWIDTH),
                "physH": dmmod.get_device_caps(hdc, dmmod.PHYSICALHEIGHT),
                "offX": dmmod.get_device_caps(hdc, dmmod.PHYSICALOFFSETX),
                "offY": dmmod.get_device_caps(hdc, dmmod.PHYSICALOFFSETY),
                "dpiX": dmmod.get_device_caps(hdc, dmmod.LOGPIXELSX),
            }
    except Exception:
        caps = None
    finally:
        if hdc:
            dmmod.delete_dc(hdc)

    if not caps or not caps.get("physW") or caps["physW"] <= 0:
        # 兜底：按纸张名义尺寸 + 300dpi + 4mm 边距估算
        mm = PORT_TO_PAPER_MM.get(preset.get("paper") or "A4", (210.0, 297.0))
        dpi = 300
        if preset.get("orientation") == "landscape":
            mm = (mm[1], mm[0])
        phys_w = int(mm[0] / 25.4 * dpi)
        phys_h = int(mm[1] / 25.4 * dpi)
        margin = int(4.0 / 25.4 * dpi)
        caps = {"physW": phys_w, "physH": phys_h, "printW": phys_w - 2 * margin,
                "printH": phys_h - 2 * margin, "offX": margin, "offY": margin, "dpiX": dpi}
        caps["estimated"] = True

    _PAPER_CACHE[key] = caps
    return dict(caps)


def preview_page(printer, preset, img):
    """按当前预设把一页画在纸张画布上，返回 JPEG bytes（不打印）。"""
    if (preset.get("orientation") or "") == "auto":
        # 预览按这一页自己的长短边决定方向，和实际打印一致
        preset = dict(preset)
        preset["orientation"] = "landscape" if img.size[0] > img.size[1] else "portrait"
    caps = paper_geometry(printer, preset)

    pw, ph = _hdc_size(caps)
    iw, ih = img.size
    if preset.get("fit", "fit") == "fit":
        ratio = min(float(pw) / max(1, iw), float(ph) / max(1, ih)) * 0.997
    else:
        ratio = 1.0
    tw, th = max(1, int(iw * ratio)), max(1, int(ih * ratio))

    canvas = Image.new("RGB", (caps["physW"], caps["physH"]), (255, 255, 255))
    paste_x = int(caps.get("offX") or 0) + (pw - tw) // 2
    paste_y = int(caps.get("offY") or 0) + (ph - th) // 2
    canvas.paste(img.convert("RGB").resize((tw, th), Image.LANCZOS), (max(0, paste_x), max(0, paste_y)))

    # 缩到合适尺寸便于传输
    scale = min(1.0, 900.0 / max(canvas.size))
    if scale < 1.0:
        canvas = canvas.resize((int(canvas.width * scale), int(canvas.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=88)
    return buf.getvalue(), caps
