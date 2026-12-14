# -*- coding: utf-8 -*-
"""打印历史（打印日志）：data/history.json。

一次打印任务记一条记录，记录里含每个文件的结果。同时对外提供"已打印标记"：
把 (规范化路径 + 文件大小) 作为键，只要打过一次就算标记过；文件大小变了视为新内容。
"""
import json
import os
import threading
import time

MAX_RECORDS = 500
PRESET_KEYS = ("id", "name", "printer", "paper", "orientation", "duplex",
               "color", "copies", "quality", "fit", "pageRange")


def file_key(path, size=None):
    try:
        path = os.path.normcase(os.path.abspath(str(path)))
    except Exception:
        path = str(path).lower()
    if size is None:
        try:
            size = os.path.getsize(path)
        except Exception:
            size = 0
    try:
        size = int(size or 0)
    except Exception:
        size = 0
    return "%s|%d" % (path, size)


class PrintLog(object):
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._records = []
        self.load()

    # ---- 存储 ----
    def load(self):
        with self._lock:
            if not os.path.exists(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    recs = raw.get("records") or []
                elif isinstance(raw, list):
                    recs = raw
                else:
                    recs = []
                self._records = [r for r in recs if isinstance(r, dict) and r.get("id")]
            except Exception:
                self._records = []

    def save(self):
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"records": self._records}, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
            except Exception:
                pass

    # ---- 写入 ----
    def add(self, record):
        with self._lock:
            self._records.insert(0, record)
            if len(self._records) > MAX_RECORDS:
                self._records = self._records[:MAX_RECORDS]
            self.save()
            return record

    def clear(self):
        with self._lock:
            n = len(self._records)
            self._records = []
            self.save()
            return n

    def delete(self, rid):
        with self._lock:
            before = len(self._records)
            self._records = [r for r in self._records if r.get("id") != rid]
            if len(self._records) == before:
                return False
            self.save()
            return True

    # ---- 查询 ----
    def all(self):
        with self._lock:
            return [dict(r) for r in self._records]

    def marks(self):
        """{fileKey: {count, last, lastText, preset}}，只统计真正打出去（非演练）且成功的文件。"""
        out = {}
        for r in self._records:
            if r.get("dryRun"):
                continue
            ts = r.get("ts") or 0
            preset = (r.get("preset") or {}).get("name") or ""
            for f in (r.get("files") or []):
                if not f.get("ok"):
                    continue
                key = f.get("key") or file_key(f.get("path") or "", f.get("size") or 0)
                item = out.get(key)
                if not item:
                    item = out[key] = {"count": 0, "last": 0, "lastText": "", "preset": preset}
                item["count"] += 1
                if ts >= item["last"]:
                    item["last"] = ts
                    item["lastText"] = time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else ""
                    item["preset"] = preset
        return out


def build_record(job):
    """把一个已完成的 PrintJob 转成日志记录。"""
    p = job.preset or {}
    preset = {}
    for k in PRESET_KEYS:
        if k in p:
            preset[k] = p[k]
    printed_set = getattr(job, "printed_files", None) or set()
    files = []
    for r in (job.results or []):
        path = r.get("file") or ""
        size = 0
        mtime = 0
        try:
            st = os.stat(path)
            size = st.st_size
            mtime = st.st_mtime
        except Exception:
            pass
        ok = bool(r.get("ok"))
        # 取消/出错的任务：只有确实送出去过的文件才算成功（准备好但还没打的不算）
        if ok and getattr(job, "phase", "") != "done" and printed_set and path not in printed_set:
            ok = False
        one = None
        pf = getattr(job, "per_file", None) or {}
        if path and str(path).lower() in pf:
            one = pf[str(path).lower()].get("name") or ""
        files.append({
            "path": path,
            "name": os.path.basename(path) if path else "",
            "size": size,
            "sizeText": _human(size),
            "mtime": mtime,
            "pages": int(r.get("pages") or 0),
            "ok": ok,
            "presetName": one or "",
            "error": r.get("error") or ("" if ok else ("已取消" if getattr(job, "phase", "") == "cancelled" else "")),
            "key": file_key(path, size),
        })
    ok_n = sum(1 for f in files if f["ok"])
    started = job.started or time.time()
    finished = job.finished or time.time()
    return {
        "id": "h_" + time.strftime("%Y%m%d%H%M%S", time.localtime(started)) + "_" + str(job.id).split("_")[-1],
        "jobId": job.id,
        "ts": started,
        "finished": finished,
        "timeText": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
        "dryRun": bool(job.dry_run),
        "phase": job.phase,
        "ok": ok_n == len(files) and bool(files),
        "fileCount": len(files),
        "okCount": ok_n,
        "failCount": len(files) - ok_n,
        "pagesDone": job.pages_done,
        "totalPages": job.total_pages,
        "elapsed": round(finished - started, 1),
        "preset": preset,
        "files": files,
    }


def _human(n):
    try:
        n = float(n)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "-"
