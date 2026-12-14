# -*- coding: utf-8 -*-
"""上次关闭时的待打印清单（data/session.json）。

只存路径 + 勾选态 + 显示名 + 该文件的预设 id，不存文件内容。
重启后由前端提问，用户点「恢复上次清单」才真正读回，避免自动堆一堆文件。
"""
import json
import os
import threading
import time

MAX_FILES = 3000


class SessionStore(object):
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._data = {"ts": 0, "files": [], "activeId": ""}
        self.load()

    def load(self):
        with self._lock:
            if not os.path.exists(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    self._data = {
                        "ts": float(raw.get("ts") or 0),
                        "activeId": raw.get("activeId") or "",
                        "files": [x for x in (raw.get("files") or []) if isinstance(x, dict) and x.get("path")],
                    }
            except Exception:
                pass

    def save(self):
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
            except Exception:
                pass

    def set(self, files, active_id=""):
        with self._lock:
            clean = []
            seen = set()
            for f in (files or [])[:MAX_FILES]:
                if not isinstance(f, dict):
                    continue
                p = str(f.get("path") or "").strip()
                if not p:
                    continue
                key = os.path.normcase(os.path.abspath(p))
                if key in seen:
                    continue
                seen.add(key)
                item = {"path": p, "checked": bool(f.get("checked", True))}
                if f.get("displayName"):
                    item["displayName"] = str(f["displayName"])
                if f.get("presetId"):
                    item["presetId"] = str(f["presetId"])
                if isinstance(f.get("override"), dict) and f["override"]:
                    item["override"] = f["override"]
                clean.append(item)
            self._data = {"ts": time.time(), "files": clean, "activeId": active_id or ""}
            self.save()
            return self.info()

    def get(self):
        with self._lock:
            ts = self._data["ts"]
            return {"ts": ts,
                    "files": [dict(x) for x in self._data["files"]],
                    "activeId": self._data["activeId"],
                    "count": len(self._data["files"]),
                    "timeText": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else ""}

    def info(self):
        with self._lock:
            ts = self._data["ts"]
            return {"count": len(self._data["files"]), "ts": ts,
                    "timeText": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else ""}

    def clear(self):
        with self._lock:
            self._data = {"ts": 0, "files": [], "activeId": ""}
            self.save()
            return {"count": 0, "ts": 0, "timeText": ""}
