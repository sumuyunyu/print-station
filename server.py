# -*- coding: utf-8 -*-
"""批量打印工作台 · 本地服务（零第三方依赖，仅标准库 + pywin32 + PIL + pypdfium2）。"""
import argparse
import hashlib
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
RES = BASE
if getattr(sys, "frozen", False):
    # 打包成 exe 后：只读资源在 _MEIPASS，可写数据放 exe 旁边（不可写则退到 %LOCALAPPDATA%）
    RES = getattr(sys, "_MEIPASS", BASE)
    BASE = os.path.dirname(os.path.abspath(sys.executable))
    try:
        os.makedirs(os.path.join(BASE, "data"), exist_ok=True)
        _probe = os.path.join(BASE, "data", ".write-test")
        with open(_probe, "w") as _f:
            _f.write("1")
        os.remove(_probe)
    except Exception:
        BASE = os.path.join(os.environ.get("LOCALAPPDATA") or BASE, "PrintStation")
sys.path.insert(0, RES)
sys.path.insert(0, BASE)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from engine import archive, convert, devmode, history, jobs, presets, printing, session, update  # noqa: E402

# ---- 版本 ----
APP_NAME = "批量打印工作台"
APP_CODE = "PrintStation"
APP_VERSION = "1.5.1"
APP_DATE = "2026-12-16"
APP_VERSION_TEXT = "%s v%s (%s)" % (APP_CODE, APP_VERSION, APP_DATE)
# 更新源：GitHub 仓库 owner/repo（公开仓库不用 token），或 https://…/version.json
# 打包给别人用之前在这里填成你的仓库，界面上也能改
UPDATE_REPO = os.environ.get("PRINTSTATION_UPDATE_REPO", "sumuyunyu/print-station").strip()

WEB = os.path.join(RES, "web")
DATA = os.path.join(BASE, "data")
CACHE = os.path.join(BASE, ".cache")
REPORTS = os.path.join(DATA, "reports")
UNZIP = os.path.join(CACHE, "unzip")
DROP = os.path.join(CACHE, "drop")

for _d in (DATA, CACHE, UNZIP, DROP):
    try:
        os.makedirs(_d, exist_ok=True)
    except Exception:
        pass

PDF_CACHE = convert.PdfCache(os.path.join(CACHE, "pdf"))
STORE = presets.PresetStore(os.path.join(DATA, "presets.json"))
UI_PREFS = presets.UiPrefs(os.path.join(DATA, "ui.json"))
HIST = history.PrintLog(os.path.join(DATA, "history.json"))
SESS = session.SessionStore(os.path.join(DATA, "session.json"))
JOB_LOCK = threading.Lock()
UPD = update.UpdateService(DATA, APP_VERSION, BASE, default_repo=UPDATE_REPO,
                          base_version_text=APP_VERSION_TEXT, on_exit=lambda: _shutdown())
JOB = {"current": None}
HTTPD = {"server": None}


def log(*args):
    print("[%s]" % time.strftime("%H:%M:%S"), *args, flush=True)


def human_size(n):
    try:
        n = float(n)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "-"


_PAPER_ORDER = ["A4", "A3", "A5", "A6", "B5", "B4", "16K", "8K", "letter", "信纸", "legal", "法律"]


def _paper_rank(name):
    low = (name or "").lower()
    for i, k in enumerate(_PAPER_ORDER):
        if low == k.lower():
            return i
    for i, k in enumerate(_PAPER_ORDER):
        if k.lower() in low:
            return 20 + i
    return 100


def _record_history(job):
    """任务结束回调：写一条打印日志（演练也记，但不参与"已打印"标记）。"""
    try:
        if job.phase not in ("done", "cancelled", "error"):
            return
        if not (job.results or []):
            return
        rec = history.build_record(job)
        HIST.add(rec)
        log("打印日志 +1：%s · %s · %d 个文件（成功 %d）" % (
            rec["id"], rec["phase"], rec["fileCount"], rec["okCount"]))
    except Exception:
        traceback.print_exc()


def _shutdown():
    srv = HTTPD.get("server")
    if srv:
        try:
            srv.shutdown()
        except Exception:
            pass


def file_info(path, deep=False):
    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    is_arch = archive.is_archive(path)
    kind = "archive" if is_arch else convert.kind_of(path)
    info = {
        "path": path,
        "name": name,
        "dir": os.path.dirname(path),
        "ext": ext,
        "kind": kind,
        "archiveKind": archive.archive_kind(path) if is_arch else "",
        "supported": convert.is_supported(path),
        "size": 0,
        "sizeText": "-",
        "mtime": 0,
        "pages": None,
        "exists": os.path.exists(path),
    }
    try:
        st = os.stat(path)
        info["size"] = st.st_size
        info["sizeText"] = human_size(st.st_size)
        info["mtime"] = st.st_mtime
    except Exception:
        pass
    if deep and info["supported"] and info["kind"] in ("pdf", "image"):
        try:
            info["pages"] = convert.count_pages(path, PDF_CACHE)
        except Exception:
            info["pages"] = None
    return info


def scan_folder(folder, recursive=True, limit=3000):
    files = []
    if not folder or not os.path.isdir(folder):
        return files, "目录不存在或无法访问"
    count = 0
    if recursive:
        for root, dirs, names in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("$RECYCLE.BIN", "System Volume Information")]
            for n in names:
                if n.startswith("~$") or n.startswith("."):
                    continue
                p = os.path.join(root, n)
                if convert.is_supported(p):
                    files.append(p)
                    count += 1
                    if count >= limit:
                        break
            if count >= limit:
                break
    else:
        try:
            for n in sorted(os.listdir(folder)):
                p = os.path.join(folder, n)
                if os.path.isfile(p) and convert.is_supported(p) and not n.startswith("~$"):
                    files.append(p)
        except Exception as exc:
            return [], str(exc)
    files.sort(key=lambda x: x.lower())
    return files[:limit], ""


def resolve_preset(payload):
    """从请求体里取预设：优先 presetId，其次内联 preset。"""
    pid = payload.get("presetId")
    if pid:
        p = STORE.get(pid)
        if p:
            return p
    inline = payload.get("preset")
    if isinstance(inline, dict):
        base = presets.normalize_preset(inline)
        base.setdefault("id", "inline")
        base["id"] = inline.get("id") or "inline"
        base["name"] = inline.get("name") or "临时预设"
        base["printer"] = inline.get("printer") or ""
        return base
    return STORE.default_preset()


class Handler(BaseHTTPRequestHandler):
    server_version = "PrintStation/1.0"

    def log_message(self, fmt, *args):
        # args[0] 可能是 HTTPStatus 之类的非字符串对象（send_error 路径），统一转成字符串
        text = " ".join(str(a) for a in args) if args else ""
        if "/api/job" in text:
            return
        log("%s %s" % (self.command, text))

    # ------------------------------------------------------------------ 工具
    def _raw_body(self):
        if hasattr(self, "_raw_cache"):
            return self._raw_cache
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        self._raw_cache = self.rfile.read(n) if n else b""
        return self._raw_cache

    def _json_body(self):
        if hasattr(self, "_body_cache"):
            return self._body_cache
        raw = self._raw_body()
        obj = {}
        if raw:
            try:
                obj = json.loads(raw.decode("utf-8"))
            except Exception:
                obj = {}
        if not isinstance(obj, dict):
            obj = {}
        self._body_cache = obj
        return obj

    def _send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _send_bytes(self, data, ctype, extra_headers=None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _send_file(self, path):
        if not os.path.isfile(path):
            self._send_json({"ok": False, "error": "not found"}, 404)
            return
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(path, "rb") as f:
            data = f.read()
        self._send_bytes(data, ctype)

    def _query(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query or "")

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        path, q = self._query()
        try:
            if path in ("/", "/index.html"):
                self._send_file(os.path.join(WEB, "index.html"))
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith("/static/"):
                rel = path[len("/static/"):].replace("/", os.sep)
                target = os.path.normpath(os.path.join(WEB, rel))
                if not target.startswith(WEB) or not os.path.isfile(target):
                    self._send_json({"ok": False, "error": "not found"}, 404)
                    return
                self._send_file(target)
                return
            if path == "/api/state":
                self._api_state()
                return
            if path == "/api/job":
                self._api_job()
                return
            if path == "/api/pages":
                p = (q.get("path") or [""])[0]
                if not p or not os.path.exists(p):
                    self._send_json({"ok": False, "error": "文件不存在"}, 400)
                    return
                self._send_json({"ok": True, "pages": convert.count_pages(p, PDF_CACHE)})
                return
            if path == "/api/caps":
                name = (q.get("printer") or [""])[0]
                self._send_json({"ok": True, "caps": devmode.printer_caps(name)})
                return
            if path == "/api/history":
                marks_only = (q.get("marks") or ["0"])[0] in ("1", "true", "yes")
                if marks_only:
                    self._send_json({"ok": True, "printed": HIST.marks()})
                    return
                self._send_json({"ok": True, "records": HIST.all(), "printed": HIST.marks()})
                return
            if path == "/api/update":
                self._api_update_status()
                return
            self._send_json({"ok": False, "error": "未知接口"}, 404)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"ok": False, "error": str(exc)}, 500)

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        path, _ = self._query()
        try:
            if path != "/api/upload":
                self._json_body()  # 预热缓存，保证后续路由都能读到同一份 body
            routes = {
                "/api/scan": self._api_scan,
                "/api/browse": self._api_browse,
                "/api/files": self._api_files,
                "/api/upload": self._api_upload,
                "/api/papers": self._api_papers,
                "/api/papers/prefs": self._api_papers_prefs,
                "/api/archive/list": self._api_archive_list,
                "/api/archive/extract": self._api_archive_extract,
                "/api/quit": self._api_quit,
                "/api/presets": self._api_presets_save,
                "/api/presets/delete": self._api_presets_delete,
                "/api/presets/default": self._api_presets_default,
                "/api/preview": self._api_preview,
                "/api/print": self._api_print,
                "/api/job/cancel": self._api_job_cancel,
                "/api/open-report": self._api_open_report,
                "/api/open-folder": self._api_open_folder,
                "/api/default-printer": self._api_set_default_printer,
                "/api/prefs": self._api_prefs,
                "/api/prefs/layout": self._api_prefs_layout,
                "/api/session": self._api_session_save,
                "/api/session/restore": self._api_session_restore,
                "/api/session/clear": self._api_session_clear,
                "/api/history/clear": self._api_history_clear,
                "/api/history/delete": self._api_history_delete,
                "/api/update/check": self._api_update_check,
                "/api/update/prefs": self._api_update_prefs,
                "/api/update/skip": self._api_update_skip,
                "/api/update/download": self._api_update_download,
                "/api/update/install": self._api_update_install,
            }
            fn = routes.get(path)
            if not fn:
                self._send_json({"ok": False, "error": "未知接口"}, 404)
                return
            fn()
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, 500)

    # -------------------------------------------------------------- 各接口
    def _api_state(self):
        printers = devmode.list_printers()
        try:
            STORE.ensure_defaults(printers[0]["name"] if printers else "")
        except Exception:
            pass
        try:
            sys_default = ""
            import win32print
            sys_default = win32print.GetDefaultPrinter()
        except Exception:
            sys_default = ""
        data = STORE.all()
        ui = UI_PREFS.get()
        self._send_json({
            "ok": True,
            "printers": printers,
            "systemDefault": sys_default,
            "papers": presets.PAPERS,
            "presets": data["presets"],
            "defaultId": data["defaultId"],
            "supportedExt": sorted(convert.SUPPORTED),
            "defaultDir": ui.get("defaultDir", ""),
            "autoLoadDir": ui.get("autoLoadDir", True),
            "presetWidth": ui.get("presetWidth", 372),
            "presetCompact": ui.get("presetCompact", False),
            "presetCollapsed": ui.get("presetCollapsed", False),
            "guideSeen": ui.get("guideSeen", False),
            "printed": HIST.marks(),
            "historyCount": len(HIST.all()),
            "session": SESS.info(),
            "appName": APP_NAME,
            "appCode": APP_CODE,
            "version": APP_VERSION,
            "versionText": APP_VERSION_TEXT,
            "update": UPD.pill(),
            "job": JOB["current"].snapshot() if JOB["current"] else None,
        })

    def _api_job(self):
        job = JOB["current"]
        self._send_json({"ok": True, "job": job.snapshot() if job else None})

    def _api_scan(self):
        body = self._json_body()
        folder = (body.get("folder") or "").strip()
        recursive = bool(body.get("recursive", True))
        if not folder:
            self._send_json({"ok": True, "folder": "", "files": []})
            return
        paths, err = scan_folder(folder, recursive)
        files = [file_info(p, deep=True) for p in paths]
        self._send_json({"ok": not err, "folder": folder, "error": err, "files": files,
                         "recursive": recursive})

    def _api_browse(self):
        """网页内建文件浏览器：无 path 时返回盘符，否则列出该目录内容。"""
        body = self._json_body()
        raw = (body.get("path") or "").strip().strip('"')
        if not raw:
            drives = []
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                root = letter + ":\\"
                if os.path.exists(root):
                    try:
                        vol = os.path.basename(os.path.dirname(root)) or root
                    except Exception:
                        vol = root
                    drives.append({"name": root, "path": root, "isDrive": True, "label": vol})
            self._send_json({"ok": True, "path": "", "root": True, "dirs": drives, "files": []})
            return

        path = os.path.abspath(raw)
        if not os.path.isdir(path):
            self._send_json({"ok": False, "error": "目录不存在：%s" % path}, 400)
            return

        dirs = []
        files = []
        err = ""
        try:
            with os.scandir(path) as it:
                entries = list(it)
        except PermissionError:
            entries = []
            err = "没有访问权限"
        except Exception as exc:
            entries = []
            err = str(exc)

        for e in entries:
            name = e.name
            if name.startswith(".") or name.startswith("$") or name in ("System Volume Information", "RECYCLE.BIN"):
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    dirs.append({"name": name, "path": e.path})
            except OSError:
                pass
        for e in entries:
            name = e.name
            if name.startswith("~$") or name.startswith("."):
                continue
            try:
                if e.is_file() and (convert.is_supported(e.path) or archive.is_archive(e.path)):
                    files.append(file_info(e.path, deep=False))
            except OSError:
                pass

        dirs.sort(key=lambda d: d["name"].lower())
        files.sort(key=lambda f: f["name"].lower())
        parent = os.path.dirname(path.rstrip("\\/"))
        if parent == path:
            parent = ""
        self._send_json({"ok": True, "path": path, "parent": parent, "dirs": dirs,
                         "files": files, "error": err})

    def _api_files(self):
        body = self._json_body()
        paths = body.get("paths") or []
        if isinstance(paths, str):
            paths = [x for x in paths.replace("\r", "\n").split("\n")]
        if not isinstance(paths, list):
            paths = []
        deep = body.get("deep", True)
        recursive = bool(body.get("recursive", True))
        files = []
        bad = []
        arch_errors = []
        for p in paths:
            p = str(p).strip().strip('"')
            if not p:
                continue
            p = os.path.abspath(p)
            if os.path.isdir(p):
                sub, _err = scan_folder(p, recursive)
                for s in sub:
                    files.append(file_info(s, deep=deep))
            elif archive.is_archive(p):
                # 直接给压缩包时，把里面所有可打印文件解出来
                try:
                    listing = archive.list_entries(p)
                    names = [e["name"] for e in listing["entries"]
                             if convert.is_supported(os.path.join("x", e["name"]))]
                    out = archive.extract(p, names, UNZIP)
                    for op in out:
                        if convert.is_supported(op):
                            files.append(file_info(op, deep=deep))
                except archive.ArchiveError as exc:
                    arch_errors.append({"path": p, "error": str(exc)})
            elif os.path.exists(p):
                files.append(file_info(p, deep=deep))
            else:
                bad.append(p)
        self._send_json({"ok": True, "files": files, "missing": bad, "archiveErrors": arch_errors})

    # ------------------------------------------------------------ 拖入上传
    def _api_upload(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query or "")
        raw_name = (q.get("name") or [""])[0]
        name = os.path.basename(raw_name.replace("\\", "/")).strip()
        if not name:
            self._send_json({"ok": False, "error": "缺少文件名"}, 400)
            return
        if not convert.is_supported(name):
            self._send_json({"ok": False, "error": "不支持的文件类型：%s" % name}, 400)
            return
        data = self._raw_body()
        if not data:
            self._send_json({"ok": False, "error": "文件是空的"}, 400)
            return
        if len(data) > 300 * 1024 * 1024:
            self._send_json({"ok": False, "error": "文件超过 300MB，建议先放到本地目录再浏览添加"}, 400)
            return
        safe = re.sub(r'[\\/:*?"<>|]', "_", name)
        digest = hashlib.sha1(data).hexdigest()[:12]
        folder = os.path.join(DROP, digest)
        try:
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, safe)
            tmp = path + ".part"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"ok": False, "error": "写入失败：%s" % exc}, 500)
            return
        info = file_info(path, deep=False)
        info["displayName"] = name
        self._send_json({"ok": True, "file": info})

    # ------------------------------------------------------------ 纸张
    def _api_papers(self):
        body = self._json_body()
        printer = (body.get("printer") or "").strip()
        if not printer:
            printers = devmode.list_printers()
            printer = printers[0]["name"] if printers else ""
        if not printer:
            self._send_json({"ok": False, "error": "没有可用打印机", "papers": []}, 400)
            return
        items = devmode.printer_papers(printer)
        prefs = UI_PREFS.get()
        used = set()
        for p in STORE.all()["presets"]:
            if not p.get("printer") or p.get("printer") == printer:
                if p.get("paper"):
                    used.add(p["paper"])
        out = []
        for it in items:
            it = dict(it)
            it["visible"] = presets.paper_is_visible(it["name"], prefs, used)
            it["used"] = it["name"] in used
            out.append(it)
        out.sort(key=lambda x: (_paper_rank(x["name"]), x["name"].lower()))
        self._send_json({"ok": True, "printer": printer, "papers": out,
                         "visibleCount": sum(1 for x in out if x["visible"]), "prefs": prefs})

    def _api_papers_prefs(self):
        body = self._json_body()
        if body.get("reset"):
            prefs = UI_PREFS.reset_papers()
        else:
            prefs = UI_PREFS.set_paper_visible(body.get("set") or {})
        self._send_json({"ok": True, "prefs": prefs})

    # ------------------------------------------------------------ 压缩包
    def _api_archive_list(self):
        body = self._json_body()
        path = (body.get("path") or "").strip()
        if not path or not os.path.exists(path):
            self._send_json({"ok": False, "error": "压缩包不存在"}, 400)
            return
        try:
            listing = archive.list_entries(path)
        except archive.ArchiveError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        for e in listing["entries"]:
            e["printable"] = convert.is_supported(os.path.join("x", e["name"]))
            e["sizeText"] = human_size(e["size"])
            e["kind"] = convert.kind_of(os.path.join("x", e["name"]))
        self._send_json({"ok": True, "path": path, "name": os.path.basename(path),
                         "kind": listing["kind"], "encrypted": listing["encrypted"],
                         "entries": listing["entries"]})

    def _api_archive_extract(self):
        body = self._json_body()
        path = (body.get("path") or "").strip()
        names = body.get("names") or []
        if not os.path.exists(path):
            self._send_json({"ok": False, "error": "压缩包不存在"}, 400)
            return
        try:
            out = archive.extract(path, names, UNZIP)
        except archive.ArchiveError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"ok": False, "error": "解压失败：%s" % exc}, 500)
            return
        files = [file_info(p, deep=True) for p in out if convert.is_supported(p)]
        skipped = len(out) - len(files)
        self._send_json({"ok": True, "files": files, "skipped": skipped,
                         "dir": os.path.dirname(out[0]) if out else ""})

    def _api_quit(self):
        self._send_json({"ok": True, "bye": True})
        threading.Timer(0.4, _shutdown).start()

    def _api_presets_save(self):
        body = self._json_body()
        p = body.get("preset") or body
        if (p or {}).get("pageRange") == "custom" and not presets.page_range_ok(p.get("pageRangeText")):
            self._send_json({"ok": False,
                             "error": "自定义页码看不懂：请写成 1-3 或 1-3,5,8-10 这样"}, 400)
            return
        saved = STORE.upsert(p)
        self._send_json({"ok": True, "preset": saved, "state": STORE.all()})

    def _api_presets_delete(self):
        body = self._json_body()
        ok = STORE.delete(body.get("id") or "")
        self._send_json({"ok": ok, "state": STORE.all()})

    def _api_presets_default(self):
        body = self._json_body()
        ok = STORE.set_default(body.get("id") or "")
        self._send_json({"ok": ok, "state": STORE.all()})

    def _api_set_default_printer(self):
        body = self._json_body()
        name = body.get("printer") or ""
        try:
            import win32print
            win32print.SetDefaultPrinter(name)
            self._send_json({"ok": True, "systemDefault": win32print.GetDefaultPrinter()})
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)

    # ------------------------------------------------------------ 界面偏好
    def _api_prefs(self):
        body = self._json_body()
        if "defaultDir" in body:
            folder = (body.get("defaultDir") or "").strip().strip('"')
            if folder:
                folder = os.path.normpath(os.path.abspath(folder))
            if folder and not os.path.isdir(folder):
                self._send_json({"ok": False, "error": "目录不存在：%s" % folder}, 400)
                return
            auto = body.get("autoLoadDir")
            prefs = UI_PREFS.set_default_dir(folder, None if auto is None else bool(auto))
            self._send_json({"ok": True, "prefs": prefs})
            return
        if "autoLoadDir" in body:
            prefs = UI_PREFS.set_default_dir(UI_PREFS.get().get("defaultDir", ""),
                                             bool(body.get("autoLoadDir")))
            self._send_json({"ok": True, "prefs": prefs})
            return
        if "guideSeen" in body:
            prefs = UI_PREFS.set_guide_seen(bool(body.get("guideSeen")))
            self._send_json({"ok": True, "prefs": prefs})
            return
        self._send_json({"ok": True, "prefs": UI_PREFS.get()})

    def _api_prefs_layout(self):
        body = self._json_body()
        prefs = UI_PREFS.set_layout(body.get("presetWidth"), body.get("presetCompact"),
                                    body.get("presetCollapsed"))
        self._send_json({"ok": True, "prefs": prefs})

    # ------------------------------------------------------------ 上次清单
    def _api_session_save(self):
        body = self._json_body()
        files = body.get("files")
        if not isinstance(files, list):
            files = []
        info = SESS.set(files, body.get("activeId") or "")
        self._send_json({"ok": True, "session": info})

    def _api_session_restore(self):
        data = SESS.get()
        self._send_json({"ok": True, "session": data})

    def _api_session_clear(self):
        self._send_json({"ok": True, "session": SESS.clear()})

    # ------------------------------------------------------------ 打印日志
    def _api_history_clear(self):
        n = HIST.clear()
        self._send_json({"ok": True, "removed": n, "records": [], "printed": {}})

    def _api_history_delete(self):
        body = self._json_body()
        rid = body.get("id") or ""
        ok = HIST.delete(rid)
        self._send_json({"ok": ok, "records": HIST.all(), "printed": HIST.marks()})

    # ------------------------------------------------------------ 软件更新
    def _api_update_status(self):
        self._send_json({"ok": True, "prefs": UPD.prefs(), "last": UPD.pill(),
                         "download": UPD.progress()})

    def _api_update_check(self):
        body = self._json_body()
        r = UPD.check(force=bool(body.get("force")))
        self._send_json(dict(r, prefs=UPD.prefs()))

    def _api_update_prefs(self):
        body = self._json_body()
        try:
            p = UPD.set_prefs(repo=body.get("repo"), token=body.get("token"),
                              auto_check=body.get("autoCheck"))
        except update.UpdateError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        self._send_json({"ok": True, "prefs": p})

    def _api_update_skip(self):
        body = self._json_body()
        self._send_json(dict(UPD.skip(body.get("version")), prefs=UPD.prefs()))

    def _api_update_download(self):
        r = UPD.download()
        self._send_json(r, 200 if r.get("ok") else 400)

    def _api_update_install(self):
        r = UPD.install()
        self._send_json(r, 200 if r.get("ok") else 400)

    def _api_preview(self):
        body = self._json_body()
        path = body.get("path") or ""
        preset = resolve_preset(body) or {}
        printer = preset.get("printer") or ""
        if not printer:
            printers = devmode.list_printers()
            printer = printers[0]["name"] if printers else ""
        if not printer:
            self._send_json({"ok": False, "error": "没有可用打印机"}, 400)
            return
        if not path or not os.path.exists(path):
            self._send_json({"ok": False, "error": "文件不存在"}, 400)
            return
        page_no = int(body.get("page") or 1)
        dpi = convert.QUALITY_DPI.get(preset.get("quality", "high"), 300)
        try:
            if convert.kind_of(path) == "image":
                gen = convert.iter_image_pages(path, dpi)
                total = convert.count_pages(path, PDF_CACHE) or 1
            else:
                pdf = PDF_CACHE.get_pdf(path)
                total = convert.count_pages(path, PDF_CACHE) or 0
                gen = convert.iter_pdf_pages(pdf, dpi=dpi, first_page=page_no, max_pages=1)
            img, label = next(iter(gen))
            data, caps = printing.preview_page(printer, preset, img)
            self._send_bytes(data, "image/jpeg", {"X-Total-Pages": max(int(total or 1), 1),
                                                  "X-Page-No": page_no})
        except StopIteration:
            self._send_json({"ok": False, "error": "该文件没有可预览的页面"}, 400)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, 500)

    def _api_print(self):
        body = self._json_body()
        files = [os.path.abspath(p) for p in (body.get("files") or []) if p]
        if not files:
            self._send_json({"ok": False, "error": "没有选择文件"}, 400)
            return
        preset = resolve_preset(body)
        if not preset:
            self._send_json({"ok": False, "error": "没有可用的预设"}, 400)
            return
        printer = preset.get("printer") or ""
        if not printer:
            printers = devmode.list_printers()
            printer = printers[0]["name"] if printers else ""
            preset["printer"] = printer
        if not printer:
            self._send_json({"ok": False, "error": "没有可用打印机"}, 400)
            return
        names = [p["name"] for p in devmode.list_printers()]
        if printer not in names:
            self._send_json({"ok": False, "error": "打印机不存在: %s" % printer}, 400)
            return

        dry_run = bool(body.get("dryRun"))

        # 单个文件指定了别的预设：这里一次性解析，失效的忽略（退回全局预设）
        per_file = {}
        raw_assign = body.get("assignments")
        if isinstance(raw_assign, dict):
            for p, pid in raw_assign.items():
                if not p or not pid:
                    continue
                one = STORE.get(str(pid))
                if not one:
                    continue
                op = one.get("printer") or printer
                if op not in names:
                    continue
                one = dict(one)
                one["printer"] = op
                per_file[os.path.abspath(str(p)).lower()] = one

        # 单文件「编辑」后的临时参数（在预设基础上改的），优先级高于上面按 id 指的预设
        # 允许只带改动的字段（例如只在列表里改了份数），先并到该文件原本的预设上再清洗
        raw_overrides = body.get("overrides")
        if isinstance(raw_overrides, dict):
            for p, ov in raw_overrides.items():
                if not p or not isinstance(ov, dict):
                    continue
                key = os.path.abspath(str(p)).lower()
                base_one = per_file.get(key) or preset
                merged = dict(base_one)
                merged.update(ov)
                one = presets.normalize_preset(merged)
                one["printer"] = one.get("printer") or printer
                if one["printer"] not in names:
                    continue
                per_file[key] = one

        with JOB_LOCK:
            cur = JOB["current"]
            if cur and cur.phase in ("preparing", "printing"):
                self._send_json({"ok": False, "error": "已有打印任务在进行中"}, 409)
                return
            job = jobs.PrintJob("job_" + uuid.uuid4().hex[:8], files, preset, PDF_CACHE,
                                dry_run=dry_run, on_finish=_record_history, per_file=per_file)
            job.start()
            JOB["current"] = job
        self._send_json({"ok": True, "job": job.snapshot(), "perFile": len(per_file)})

    def _api_job_cancel(self):
        job = JOB["current"]
        if not job:
            self._send_json({"ok": False, "error": "没有进行中的任务"}, 400)
            return
        job.cancel()
        self._send_json({"ok": True, "job": job.snapshot()})

    def _api_open_report(self):
        body = self._json_body()
        job = JOB["current"]
        if not job:
            self._send_json({"ok": False, "error": "没有任务"}, 400)
            return
        try:
            path = job.write_report(REPORTS)
            os.startfile(path)
            self._send_json({"ok": True, "path": path})
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, 500)

    def _api_open_folder(self):
        body = self._json_body()
        p = body.get("path") or ""
        try:
            if p and os.path.exists(p):
                if os.path.isdir(p):
                    os.startfile(p)
                else:
                    os.startfile(os.path.dirname(p))
                self._send_json({"ok": True})
            else:
                self._send_json({"ok": False, "error": "路径不存在"}, 400)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, 500)


def find_port(preferred=8765, tries=30):
    for i in range(tries):
        port = preferred + i
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def _already_running(port):
    """同端口已经有工作台在跑时直接复用，避免重复开实例。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            pass
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port, timeout=1.2) as r:
            return b"presets" in r.read()
    except Exception:
        return False


def _setup_frozen_log():
    """windowed exe 没有控制台，把输出落到 exe 同目录的日志里。"""
    if not getattr(sys, "frozen", False):
        return
    try:
        path = os.path.join(BASE, "print-station.log")
        stream = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
        print("\n===== %s =====" % time.strftime("%Y-%m-%d %H:%M:%S"))
    except Exception:
        pass


def selftest():
    """打包后自检：不启动服务，只把关键依赖跑一遍。"""
    log("版本: %s" % APP_VERSION_TEXT)
    log("BASE=%s" % BASE)
    log("RES=%s" % RES)
    ok = True
    try:
        printers = devmode.list_printers()
        log("打印机: %d 台 %s" % (len(printers), [p["name"] for p in printers[:2]]))
        if printers:
            papers = devmode.printer_papers(printers[0]["name"])
            log("纸张: %d 种，例: %s" % (len(papers), [p["name"] for p in papers[:4]]))
    except Exception as exc:
        ok = False
        log("打印机枚举失败: %s" % exc)
    try:
        import pypdfium2  # noqa: F401
        import PIL  # noqa: F401
        log("pypdfium2 / PIL: OK")
    except Exception as exc:
        ok = False
        log("渲染库缺失: %s" % exc)
    try:
        import py7zr  # noqa: F401
        log("py7zr: OK")
    except Exception as exc:
        ok = False
        log("py7zr 缺失: %s" % exc)
    try:
        conv = convert.Converter()
        alive = conv.probe()
        conv.quit_all()
        log("Office COM: %s" % ("可用" if alive else "不可用（仅 PDF/图片）"))
    except Exception as exc:
        log("COM 检测失败: %s" % exc)
    try:
        idx = os.path.join(WEB, "index.html")
        log("界面资源: %s (%s)" % ("OK" if os.path.exists(idx) else "缺失", idx))
        ok = ok and os.path.exists(idx)
    except Exception:
        ok = False
    try:
        log("打印日志: %d 条 (%s)" % (len(HIST.all()), HIST.path))
        sinfo = SESS.info()
        log("上次清单: %d 个文件%s" % (sinfo["count"], (" · " + sinfo["timeText"]) if sinfo["timeText"] else ""))
    except Exception as exc:
        log("打印日志读取失败: %s" % exc)
    try:
        p = UPD.prefs()
        log("更新源: %s · 自动检查 %s · 当前 %s"
            % (p["sourceHint"], "开" if p["autoCheck"] else "关", p["currentText"]))
        log("版本比较: 1.4.0>1.3.9 %s / 1.10.0>1.9.9 %s"
            % (update.is_newer("1.4.0", "1.3.9"), update.is_newer("1.10.0", "1.9.9")))
    except Exception as exc:
        ok = False
        log("更新模块异常: %s" % exc)
    try:
        ui = UI_PREFS.get()
        log("默认目录: %s%s" % (ui.get("defaultDir") or "（未设置）",
                               " · 启动自动载入" if ui.get("autoLoadDir") else " · 手动载入"))
    except Exception as exc:
        log("界面偏好读取失败: %s" % exc)
    log("自检结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 2


def main():
    ap = argparse.ArgumentParser(description="批量打印工作台")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--selftest", action="store_true", help="只做依赖自检后退出")
    args = ap.parse_args()

    _setup_frozen_log()
    if args.selftest:
        return selftest()
    if _already_running(args.port):
        url = "http://127.0.0.1:%d/" % args.port
        log("已有实例在运行，直接打开：%s" % url)
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    PDF_CACHE.purge(older_days=14)
    archive.purge(UNZIP, days=7)
    archive.purge(DROP, days=3)
    archive.purge(UPD.update_dir, days=2)   # 更新包留着方便回滚，两天后清掉
    port = find_port(args.port)
    if not port:
        log("找不到可用端口")
        return 1
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    HTTPD["server"] = httpd
    url = "http://127.0.0.1:%d/" % port
    log("=" * 52)
    log("  %s" % APP_NAME)
    log("  %s" % APP_VERSION_TEXT)
    log("  地址: %s" % url)
    log("  数据目录: %s" % BASE)
    log("=" * 52)
    if not args.no_browser:
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
