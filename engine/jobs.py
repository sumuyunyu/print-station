# -*- coding: utf-8 -*-
"""批量打印任务：先统一准备（Office → PDF），再逐文件送打印机。"""
import os
import threading
import time
import traceback

from . import convert, presets, printing


class PrintJob(object):
    PHASES = ("idle", "preparing", "printing", "done", "cancelled", "error")

    def __init__(self, job_id, files, preset, cache, dry_run=False, on_finish=None, per_file=None):
        self.id = job_id
        self.files = list(files)
        self.preset = dict(preset)
        self.cache = cache
        self.dry_run = dry_run
        # 单个文件的预设覆盖：{规范路径小写: 预设 dict}
        self.per_file = {}
        for k, v in (per_file or {}).items():
            if isinstance(v, dict):
                self.per_file[str(k).lower()] = dict(v)

        self.phase = "preparing"
        self.message = "准备中"
        try:
            self.copies = max(1, int(self.preset.get("copies") or 1))
        except Exception:
            self.copies = 1
        self.prep_index = 0
        self.prep_total = len(self.files)
        self.total_pages = 0
        self.pages_done = 0
        self.current_file = ""
        self.current_page_label = ""
        self.started = time.time()
        self.finished = None
        self.results = []       # [{file, ok, pages, error}]
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self.report_path = ""
        self.on_finish = on_finish
        self._finished_once = False
        self.printed_files = set()   # 真正送出去过的文件（取消时用来区分"准备了"和"打过了"）

    # ---- 状态 ----
    def cancel(self):
        self._cancel.set()
        self.message = "正在取消…"

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def snapshot(self):
        with self._lock:
            pct = 0.0
            if self.phase == "preparing" and self.prep_total:
                pct = 100.0 * self.prep_index / max(1, self.prep_total) * 0.25
            elif self.phase in ("printing", "done") and self.total_pages:
                pct = 25.0 + 75.0 * self.pages_done / max(1, self.total_pages)
            if self.phase == "done":
                pct = 100.0
            elapsed = (self.finished or time.time()) - self.started
            return {
                "id": self.id,
                "phase": self.phase,
                "message": self.message,
                "percent": round(min(100.0, pct), 1),
                "prepIndex": self.prep_index,
                "prepTotal": self.prep_total,
                "pagesDone": self.pages_done,
                "totalPages": self.total_pages,
                "currentFile": self.current_file,
                "currentPage": self.current_page_label,
                "elapsed": round(elapsed, 1),
                "copies": self.preset.get("copies", 1),
                "results": list(self.results),
                "dryRun": self.dry_run,
                "reportPath": self.report_path,
            }

    # ---- 主流程 ----
    def start(self):
        t = threading.Thread(target=self._run, name="print-job-%s" % self.id, daemon=True)
        t.start()
        return t

    def _run(self):
        try:
            self._prepare()
            if self.cancelled:
                self._finish("cancelled", "已取消")
                return
            self._print_all()
            self._finish("done", "全部完成")
        except printing.Cancelled:
            self._finish("cancelled", "已取消")
        except Exception as exc:
            self.message = "出错: %s" % exc
            self.results.append({"file": self.current_file, "ok": False, "error": str(exc)})
            traceback.print_exc()
            self._finish("error", self.message)
        finally:
            try:
                self.cache.converter.quit_all()
            except Exception:
                pass

    def _finish(self, phase, message):
        with self._lock:
            # 同一任务只认第一次结束（_print_all 里可能已置 error，_run 别再覆盖成 done）
            if self._finished_once:
                return
            self._finished_once = True
            self.phase = phase
            self.message = message
            self.finished = time.time()
        cb = self.on_finish
        if cb:
            try:
                cb(self)
            except Exception:
                traceback.print_exc()

    # ---- 每个文件用哪套预设 ----
    def preset_for(self, path):
        p = self.per_file.get(str(path).lower())
        if p:
            merged = dict(self.preset)
            merged.update(p)
            if not merged.get("printer"):
                merged["printer"] = self.preset.get("printer")
            return merged
        return self.preset

    def copies_for(self, path):
        try:
            return max(1, int(self.preset_for(path).get("copies") or 1))
        except Exception:
            return 1

    def _prepare(self):
        """把 Office 文档转成 PDF（走磁盘缓存），顺带统计总页数。"""
        prepared = []
        for i, path in enumerate(self.files):
            if self.cancelled:
                return
            self.current_file = path
            self.current_page_label = ""
            self.message = "准备 %d/%d · %s" % (i + 1, len(self.files), os.path.basename(path))
            try:
                if not os.path.exists(path):
                    raise RuntimeError("文件不存在")
                pages = convert.count_pages(path, self.cache)
                if pages <= 0:
                    # 让 count_pages 的异常暴露出来（例如 Office 转换失败）
                    self.cache.get_pdf(path, on_log=None)
                    pages = max(1, convert.count_pages(path, self.cache))
                prepared.append((path, pages))
                self.total_pages += pages * self.copies_for(path)
                self.results.append({"file": path, "ok": True, "pages": pages, "error": ""})
            except Exception as exc:
                self.results.append({"file": path, "ok": False, "pages": 0, "error": str(exc)})
            self.prep_index = i + 1
        self._prepared = prepared
        self.message = "已就绪：%d 个文件 / %d 页" % (len(prepared), self.total_pages)

    def _print_all(self):
        prepared = getattr(self, "_prepared", [])
        if not prepared:
            self._finish("error", "没有可打印的文件")
            return
        with self._lock:
            self.phase = "printing"
            self.message = "打印中"

        for path, pages in prepared:
            if self.cancelled:
                raise printing.Cancelled()
            self.current_file = path
            preset = self.preset_for(path)
            dpi = convert.QUALITY_DPI.get(preset.get("quality", "high"), 300)
            page_range = preset.get("pageRange", "all")
            want_pages = presets.parse_pages(preset.get("pageRangeText")) if page_range == "custom" else None
            copies = self.copies_for(path)
            base_factory = convert.make_page_factory(path, self.cache, dpi=dpi)

            def factory(base=base_factory, page_range=page_range, want_pages=want_pages):
                for idx, (img, label) in enumerate(base()):
                    one_based = idx + 1
                    if want_pages is not None:
                        if one_based not in want_pages:
                            continue
                    elif page_range == "odd" and one_based % 2 == 0:
                        continue
                    elif page_range == "even" and one_based % 2 == 1:
                        continue
                    yield img, label

            def on_page(done, total, label, name=os.path.basename(path), copies=copies, preset=preset):
                self.pages_done = self.pages_done + copies
                self.current_page_label = label
                self.message = "打印中 · %s · %s%s" % (
                    name, label, (" · " + preset.get("name", "")) if self.per_file else "")

            try:
                printing.run_job(
                    preset.get("printer") or self.preset.get("printer"),
                    preset,
                    factory,
                    os.path.basename(path),
                    on_page=on_page,
                    cancel=lambda: self.cancelled,
                    dry_run=self.dry_run,
                )
                self.printed_files.add(path)
            except printing.Cancelled:
                raise
            except Exception as exc:
                for r in self.results:
                    if r["file"] == path:
                        r["ok"] = False
                        r["error"] = str(exc)
                traceback.print_exc()

    # ---- 报告 ----
    def write_report(self, folder):
        os.makedirs(folder, exist_ok=True)
        name = "打印报告_%s.txt" % time.strftime("%Y%m%d_%H%M%S", time.localtime(self.started))
        path = os.path.join(folder, name)
        p = self.preset
        lines = [
            "批量打印报告",
            "=" * 46,
            "时间: %s" % time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started)),
            "打印机: %s" % p.get("printer"),
            "预设: %s" % p.get("name", "(未命名)"),
            "规格: %s / %s / %s / %s / %s 份 / %s" % (
                p.get("paper"), {"landscape": "横向", "auto": "自动"}.get(p.get("orientation"), "纵向"),
                {"simplex": "单面", "long": "双面(长边)", "short": "双面(短边)"}.get(p.get("duplex"), "单面"),
                "彩色" if p.get("color") == "color" else "黑白",
                p.get("copies", 1),
                {"all": "全部页", "odd": "仅奇数页", "even": "仅偶数页"}.get(p.get("pageRange"), "全部页")),
            "结果: %s" % self.message,
            "页数: %d / %d" % (self.pages_done, self.total_pages),
            "-" * 46,
        ]
        ok = sum(1 for r in self.results if r["ok"])
        lines.append("成功 %d 个，失败 %d 个" % (ok, len(self.results) - ok))
        for r in self.results:
            flag = "OK  " if r["ok"] else "FAIL"
            one = ""
            p = self.preset_for(r.get("file") or "")
            if self.per_file:
                one = "  预设: %s" % (p.get("name") or "")
            lines.append("[%s] %s%s%s%s" % (
                flag, r["file"],
                ("  (%s 页)" % r.get("pages")) if r["ok"] else "",
                one,
                ("  <- " + r.get("error", "")) if not r["ok"] else ""))
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        self.report_path = path
        return path
