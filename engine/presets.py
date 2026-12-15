# -*- coding: utf-8 -*-
"""打印预设的持久化存储（data/presets.json）。"""
import json
import os
import threading
import uuid

DEFAULTS = [
    ("A4 黑白 · 单面 · 1 份", {"paper": "A4", "orientation": "portrait", "duplex": "simplex",
                              "color": "mono", "copies": 1, "quality": "high", "fit": "fit",
                              "pageRange": "all", "note": "日常黑白文稿"}),
    ("A4 黑白 · 双面长边 · 1 份", {"paper": "A4", "orientation": "portrait", "duplex": "long",
                                  "color": "mono", "copies": 1, "quality": "high", "fit": "fit",
                                  "pageRange": "all", "note": "省纸双面"}),
    ("A4 彩色 · 单面 · 1 份", {"paper": "A4", "orientation": "portrait", "duplex": "simplex",
                              "color": "color", "copies": 1, "quality": "best", "fit": "fit",
                              "pageRange": "all", "note": "彩页/图纸"}),
]

FIELDS = ["paper", "paperId", "orientation", "duplex", "color", "copies", "quality", "fit",
          "pageRange", "pageRangeText"]
# 保底纸张名（驱动枚举失败时使用）
PAPERS = ["A4", "A3", "A5", "B4", "B5", "Letter", "Legal", "Folio(16K)", "Tabloid(11x17)"]


def parse_pages(text):
    """把 "1-3,5,8-10" 解析成页码集合；空或无效返回 None（表示全部页）。"""
    s = (text or "").strip().lower()
    s = s.replace("，", ",").replace("－", "-").replace("—", "-").replace("–", "-").replace(" ", "")
    s = s.replace("页", "")
    if not s:
        return None
    out = set()
    for part in s.split(","):
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            try:
                a = int(a)
                b = int(b)
            except Exception:
                continue
            if a > b:
                a, b = b, a
            if b - a > 5000:
                b = a + 5000
            out.update(range(a, b + 1))
        else:
            try:
                out.add(int(part))
            except Exception:
                pass
    out = {n for n in out if n >= 1}
    return out or None


def page_range_ok(text):
    """自定义页码至少能解析出 1 页。"""
    return parse_pages(text) is not None

# 纸张下拉里默认显示的匹配词（命中即显示，用户可在"管理纸张"里改）
DEFAULT_VISIBLE_TOKENS = [
    "A4", "A3", "A5", "A6", "B4", "B5", "B6", "16K", "8K",
    "letter", "信纸", "legal", "法律",
    "发票", "凭证", "收据", "票据", "自定义", "custom",
]


class PresetStore(object):
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._data = {"presets": [], "defaultId": ""}
        self.load()

    # ---- 基础 ----
    def load(self):
        with self._lock:
            if os.path.exists(self.path):
                try:
                    with open(self.path, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    if isinstance(raw, dict):
                        self._data = {"presets": list(raw.get("presets") or []),
                                      "defaultId": raw.get("defaultId") or ""}
                except Exception:
                    self._data = {"presets": [], "defaultId": ""}
        self._normalize()

    def save(self):
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)

    def _normalize(self):
        with self._lock:
            ids = set()
            clean = []
            for p in self._data["presets"]:
                if not isinstance(p, dict) or not p.get("id"):
                    continue
                if p["id"] in ids:
                    continue
                ids.add(p["id"])
                item = normalize_preset(p)
                item["id"] = p["id"]
                clean.append(item)
            self._data["presets"] = clean
            if self._data["defaultId"] not in ids:
                self._data["defaultId"] = clean[0]["id"] if clean else ""

    # ---- 查询 ----
    def all(self):
        with self._lock:
            return {"presets": [dict(p) for p in self._data["presets"]],
                    "defaultId": self._data["defaultId"]}

    def get(self, pid):
        with self._lock:
            for p in self._data["presets"]:
                if p["id"] == pid:
                    return dict(p)
        return None

    def default_preset(self):
        with self._lock:
            for p in self._data["presets"]:
                if p["id"] == self._data["defaultId"]:
                    return dict(p)
            return dict(self._data["presets"][0]) if self._data["presets"] else None

    # ---- 变更 ----
    def upsert(self, payload):
        with self._lock:
            pid = payload.get("id") or ("ps_" + uuid.uuid4().hex[:8])
            base = self.get(pid) or {"id": pid}
            for k in ["name", "printer", "note"]:
                if k in payload:
                    base[k] = payload[k]
            for k in FIELDS:
                if k in payload:
                    base[k] = payload[k]
            base["id"] = pid
            cand = (str(base.get("name") or "").strip() or "未命名预设")[:40]
            for other in self._data["presets"]:
                if other.get("id") != pid and \
                        str(other.get("name") or "").strip().casefold() == cand.casefold():
                    raise ValueError("已有同名预设「%s」，换个名字吧" % other.get("name"))
            self._data["presets"] = [p for p in self._data["presets"] if p["id"] != pid]
            self._data["presets"].append(base)
            self._normalize()
            if not self._data["defaultId"]:
                self._data["defaultId"] = pid
            self.save()
            return self.get(pid)

    def delete(self, pid):
        with self._lock:
            before = len(self._data["presets"])
            self._data["presets"] = [p for p in self._data["presets"] if p["id"] != pid]
            if len(self._data["presets"]) == before:
                return False
            if self._data["defaultId"] == pid:
                self._data["defaultId"] = self._data["presets"][0]["id"] if self._data["presets"] else ""
            self.save()
            return True

    def set_default(self, pid):
        with self._lock:
            if not any(p["id"] == pid for p in self._data["presets"]):
                return False
            self._data["defaultId"] = pid
            self.save()
            return True

    def ensure_defaults(self, printer_name):
        """首次运行时，按默认打印机生成几套常用预设。"""
        with self._lock:
            if self._data["presets"]:
                return False
            for name, opts in DEFAULTS:
                item = {"id": "ps_" + uuid.uuid4().hex[:8], "name": name, "printer": printer_name,
                        "note": opts.pop("note", "")}
                item.update(opts)
                self._data["presets"].append(item)
            self._data["defaultId"] = self._data["presets"][0]["id"]
            self._normalize()
            self.save()
            return True


class UiPrefs(object):
    """界面偏好（纸张下拉显示哪些 / 默认打开目录），存 data/ui.json。"""

    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._data = {"paperVisible": {}, "paperPinned": [], "defaultDir": "", "autoLoadDir": True,
                      "presetWidth": 372, "presetCompact": False,
                      "presetCollapsed": False, "guideSeen": False}
        self.load()

    def load(self):
        with self._lock:
            if os.path.exists(self.path):
                try:
                    with open(self.path, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    if isinstance(raw, dict):
                        self._data = {
                            "paperVisible": dict(raw.get("paperVisible") or {}),
                            "paperPinned": list(raw.get("paperPinned") or []),
                            "defaultDir": (raw.get("defaultDir") or "").strip(),
                            "autoLoadDir": bool(raw.get("autoLoadDir", True)),
                            "presetWidth": _clamp_width(raw.get("presetWidth")),
                            "presetCompact": bool(raw.get("presetCompact", False)),
                            "presetCollapsed": bool(raw.get("presetCollapsed", False)),
                            "guideSeen": bool(raw.get("guideSeen", False)),
                        }
                except Exception:
                    pass

    def save(self):
        with self._lock:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)

    def get(self):
        with self._lock:
            return {"paperVisible": dict(self._data["paperVisible"]),
                    "paperPinned": list(self._data["paperPinned"]),
                    "defaultDir": self._data["defaultDir"],
                    "autoLoadDir": bool(self._data["autoLoadDir"]),
                    "presetWidth": int(self._data.get("presetWidth") or 372),
                    "presetCompact": bool(self._data.get("presetCompact")),
                    "presetCollapsed": bool(self._data.get("presetCollapsed")),
                    "guideSeen": bool(self._data.get("guideSeen"))}

    def set_layout(self, width=None, compact=None, collapsed=None):
        with self._lock:
            if width is not None:
                self._data["presetWidth"] = _clamp_width(width)
            if compact is not None:
                self._data["presetCompact"] = bool(compact)
            if collapsed is not None:
                self._data["presetCollapsed"] = bool(collapsed)
            self.save()
            return self.get()

    def set_guide_seen(self, seen=True):
        with self._lock:
            self._data["guideSeen"] = bool(seen)
            self.save()
            return self.get()

    def set_default_dir(self, folder, auto_load=None):
        with self._lock:
            folder = (folder or "").strip().strip('"')
            self._data["defaultDir"] = folder
            if auto_load is not None:
                self._data["autoLoadDir"] = bool(auto_load)
            self.save()
            return self.get()

    def set_paper_visible(self, mapping):
        with self._lock:
            for name, val in (mapping or {}).items():
                name = str(name)
                if val is None:
                    self._data["paperVisible"].pop(name, None)
                else:
                    self._data["paperVisible"][name] = bool(val)
            self.save()
            return self.get()

    def reset_papers(self):
        with self._lock:
            self._data["paperVisible"] = {}
            self.save()
            return self.get()


ORIENTATIONS = ("portrait", "landscape", "auto")
PAGE_RANGES = ("all", "odd", "even", "custom")


def normalize_preset(p):
    """把一份预设（含单文件覆盖）清洗成安全值，供存储与打印共用。"""
    p = p or {}
    item = {
        "name": (p.get("name") or "未命名预设").strip()[:40],
        "printer": (p.get("printer") or "").strip(),
        "paper": (str(p.get("paper")).strip() if p.get("paper") else "A4"),
        "orientation": p.get("orientation") if p.get("orientation") in ORIENTATIONS else "portrait",
        "duplex": p.get("duplex") if p.get("duplex") in ("simplex", "long", "short") else "simplex",
        "color": p.get("color") if p.get("color") in ("color", "mono") else "mono",
        "quality": p.get("quality") if p.get("quality") in ("normal", "high", "best") else "high",
        "fit": p.get("fit") if p.get("fit") in ("fit", "actual") else "fit",
        "pageRange": p.get("pageRange") if p.get("pageRange") in PAGE_RANGES else "all",
        "pageRangeText": (p.get("pageRangeText") or "").strip()[:60],
        "note": p.get("note") or "",
    }
    if item["pageRange"] == "custom" and not page_range_ok(item["pageRangeText"]):
        # 自定义页码写了看不懂的内容时退回全部页，避免悄悄只打一页
        item["pageRange"] = "all"
        item["pageRangeText"] = ""
    try:
        item["copies"] = max(1, min(999, int(p.get("copies") or 1)))
    except Exception:
        item["copies"] = 1
    try:
        pid = int(p.get("paperId") or 0)
        if pid > 0:
            item["paperId"] = pid
    except Exception:
        pass
    return item


def _clamp_width(w):
    try:
        w = int(float(w))
    except Exception:
        return 372
    return max(250, min(580, w))


def _norm_paper(s):
    import re
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", (s or "").lower()).strip()


def paper_is_visible(name, prefs, used_names=()):
    """决定纸张是否出现在下拉框里：用户显式设置 > 预设里用过 > 关键词默认命中。"""
    name = (name or "").strip()
    if not name:
        return False
    explicit = (prefs.get("paperVisible") or {}).get(name)
    if explicit is not None:
        return bool(explicit)
    if name in (used_names or ()):
        return True
    n = _norm_paper(name)
    for tok in DEFAULT_VISIBLE_TOKENS:
        t = _norm_paper(tok)
        if not t:
            continue
        # 前缀命中（A4 / 发票new / 16K 195x270 毫米），或作为最后一个词命中（信封 B5）
        if n == t or n.startswith(t) or n.endswith(" " + t):
            return True
    return False
