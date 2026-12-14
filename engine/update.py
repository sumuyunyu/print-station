# -*- coding: utf-8 -*-
"""软件更新：检查新版本、下载安装包、退出后替换 exe 并重启。

三条原则
1. 只读网络、只写自己目录下的 update/，绝不碰用户的打印数据（data/ 里的预设、日志）
2. 更新源可配：GitHub 仓库（owner/name）走 Releases API，或者任意 http(s) 地址
   指向一份 version.json（自建/镜像/公司内网都能用），两者归一化成同样的结构
3. 下载要能验：优先用 GitHub 给的 sha256 摘要，其次看发布说明里的 sha256，
   对不上直接丢弃，不拿一个坏包去覆盖用户的软件

Windows 不能替换正在运行的 exe，所以安装动作交给一个临时 .bat：
等本进程退出 → 备份旧 exe → 覆盖 → 启动新版。bat 里的路径统一走 8.3 短名，
全 ASCII，绕开中文路径与 cmd 编码的坑。
"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

UA = "JXY-PrintStation-Updater/1.0"
CHECK_INTERVAL = 6 * 3600          # 自动检查的最小间隔（秒）
MAX_JSON = 2 * 1024 * 1024         # 元数据上限
MAX_DOWNLOAD = 400 * 1024 * 1024   # 安装包上限
GITHUB_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def parse_version(text):
    """'v1.4.0' / 'JXY-PrintStation v1.4.0 (2026-12-14)' → (1, 4, 0)。"""
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def is_newer(latest, current):
    return parse_version(latest) > parse_version(current)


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


def _pick_exe(name):
    low = (name or "").lower()
    return low.endswith(".exe") and ".old" not in low and ".bak" not in low


def _pick_zip(name):
    low = (name or "").lower()
    return low.endswith(".zip")


class UpdateError(Exception):
    pass


class UpdateService(object):
    def __init__(self, data_dir, current_version, base_dir, default_repo="",
                 base_version_text="", on_exit=None):
        self.data_dir = data_dir
        self.base = base_dir
        self.current = str(current_version or "")
        self.version_text = base_version_text or ("v" + self.current)
        self.default_repo = (default_repo or "").strip()
        self.on_exit = on_exit
        self.update_dir = os.path.join(base_dir, "update")
        self.path = os.path.join(data_dir, "update.json")
        self._lock = threading.RLock()
        self._dl_lock = threading.Lock()
        self._data = {
            "repo": self.default_repo,
            "token": "",
            "autoCheck": True,
            "skipped": "",
            "lastCheck": 0,
            "lastResult": {},
        }
        self._dl = {"state": "idle", "received": 0, "total": 0, "percent": 0,
                    "version": "", "name": "", "error": "", "path": "", "startedAt": 0}
        self.load()

    # ------------------------------------------------------------ 偏好存取
    def load(self):
        with self._lock:
            if not os.path.exists(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if not isinstance(raw, dict):
                    return
                self._data = {
                    "repo": str(raw.get("repo") or self.default_repo).strip(),
                    "token": str(raw.get("token") or ""),
                    "autoCheck": bool(raw.get("autoCheck", True)),
                    "skipped": str(raw.get("skipped") or ""),
                    "lastCheck": float(raw.get("lastCheck") or 0),
                    "lastResult": raw.get("lastResult") if isinstance(raw.get("lastResult"), dict) else {},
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

    def prefs(self):
        """对外不返回 token 原文，只说有没有存。"""
        with self._lock:
            repo = self._data["repo"]
            return {
                "repo": repo,
                "hasToken": bool(self._data["token"]),
                "autoCheck": bool(self._data["autoCheck"]),
                "skipped": self._data["skipped"],
                "lastCheck": self._data["lastCheck"],
                "lastCheckText": (time.strftime("%m-%d %H:%M", time.localtime(self._data["lastCheck"]))
                                  if self._data["lastCheck"] else ""),
                "configured": bool(repo),
                "current": self.current,
                "currentText": self.version_text,
                "isGithub": bool(GITHUB_RE.match(repo or "")),
                "sourceHint": self._source_hint(repo),
            }

    @staticmethod
    def _source_hint(repo):
        if not repo:
            return "未设置"
        if GITHUB_RE.match(repo):
            return "GitHub Releases · " + repo
        if repo.lower().startswith(("http://", "https://")):
            return "自建更新源 · " + repo
        return "格式不对"

    def set_prefs(self, repo=None, token=None, auto_check=None):
        with self._lock:
            if repo is not None:
                repo = str(repo).strip()
                if repo and not (GITHUB_RE.match(repo) or repo.lower().startswith(("http://", "https://"))):
                    raise UpdateError("更新源要写成 owner/仓库名，或 http(s)://…/version.json")
                if repo != self._data["repo"]:
                    # 换源后旧的检查结果作废，跳过记录也没意义了
                    self._data["lastResult"] = {}
                    self._data["lastCheck"] = 0
                    self._data["skipped"] = ""
                self._data["repo"] = repo
            if token is not None:
                self._data["token"] = str(token).strip()
            if auto_check is not None:
                self._data["autoCheck"] = bool(auto_check)
            self.save()
            return self.prefs()

    def skip(self, version):
        with self._lock:
            self._data["skipped"] = str(version or "").strip()
            self.save()
            return {"ok": True, "skipped": self._data["skipped"]}

    # ------------------------------------------------------------ 网络
    def _headers(self, accept=None):
        h = {"User-Agent": UA, "Accept": accept or "application/vnd.github+json"}
        with self._lock:
            token = self._data["token"]
        if token:
            h["Authorization"] = "Bearer " + token
        return h

    def _get_json(self, url, accept=None, timeout=10):
        req = urllib.request.Request(url, headers=self._headers(accept))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read(MAX_JSON + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise UpdateError("更新源拒绝访问（%d）：仓库是私有的就填一个只读 token，"
                                  "公开仓库多半是接口限流，稍后再试" % exc.code)
            if exc.code == 404:
                raise UpdateError("更新源不存在（404）：检查仓库名和是否已发布 Release")
            raise UpdateError("更新源返回 %d" % exc.code)
        except urllib.error.URLError as exc:
            raise UpdateError("连不上更新源：%s" % getattr(exc, "reason", exc))
        except Exception as exc:
            raise UpdateError("读取更新源失败：%s" % exc)
        if len(raw) > MAX_JSON:
            raise UpdateError("更新源返回的数据太大")
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            raise UpdateError("更新源返回的不是合法 JSON")

    def _remote(self):
        """把两种更新源归一化成同一份描述。"""
        with self._lock:
            repo = self._data["repo"]
        if not repo:
            raise UpdateError("还没设置更新源：在「检查更新」里填 GitHub 仓库名（owner/repo）")
        if GITHUB_RE.match(repo):
            return self._remote_github(repo)
        return self._remote_json(repo)

    def _remote_github(self, repo):
        url = "https://api.github.com/repos/%s/releases/latest" % repo
        d = self._get_json(url)
        if not isinstance(d, dict) or d.get("message"):
            raise UpdateError("GitHub 没返回 Release：%s" % (d or {}).get("message", "未知原因"))
        version = d.get("tag_name") or d.get("name") or ""
        assets = []
        for a in (d.get("assets") or []):
            if not isinstance(a, dict):
                continue
            assets.append({
                "name": a.get("name") or "",
                "url": a.get("browser_download_url") or "",
                "size": int(a.get("size") or 0),
                "sha256": (a.get("digest") or "").replace("sha256:", "") if isinstance(a.get("digest"), str) else "",
            })
        notes = d.get("body") or ""
        picked = next((a for a in assets if _pick_exe(a["name"])), None)
        if not picked:
            picked = next((a for a in assets if _pick_zip(a["name"])), None)
        if picked and not picked.get("sha256"):
            m = re.search(r"sha256[:：]\s*([0-9a-fA-F]{64})", notes or "")
            if m:
                picked["sha256"] = m.group(1).lower()
        return {
            "version": str(version),
            "date": (d.get("published_at") or "")[:10],
            "notes": notes,
            "pageUrl": d.get("html_url") or ("https://github.com/%s/releases" % repo),
            "asset": picked,
            "source": "GitHub · %s" % repo,
            "prerelease": bool(d.get("prerelease")),
        }

    def _remote_json(self, url):
        d = self._get_json(url, accept="application/json")
        if not isinstance(d, dict):
            raise UpdateError("version.json 格式不对：要是一个对象")
        asset = d.get("asset") or {}
        if not isinstance(asset, dict):
            asset = {}
        name = asset.get("name") or ""
        link = asset.get("url") or d.get("downloadUrl") or ""
        if link and not name:
            name = os.path.basename(link.split("?")[0])
        picked = {
            "name": name,
            "url": link,
            "size": int(asset.get("size") or 0),
            "sha256": str(asset.get("sha256") or d.get("sha256") or "").lower(),
        } if link else None
        return {
            "version": str(d.get("version") or d.get("tag") or ""),
            "date": str(d.get("date") or "")[:10],
            "notes": str(d.get("notes") or d.get("body") or ""),
            "pageUrl": str(d.get("pageUrl") or d.get("htmlUrl") or ""),
            "asset": picked,
            "source": "自建更新源",
            "prerelease": False,
        }

    # ------------------------------------------------------------ 检查
    def check(self, force=False):
        with self._lock:
            cached = dict(self._data["lastResult"])
            last_check = self._data["lastCheck"]
            skipped = self._data["skipped"]
            repo = self._data["repo"]
        if not repo:
            return {"ok": True, "configured": False, "hasUpdate": False,
                    "message": "还没设置更新源，点下方「更新设置」填 GitHub 仓库名"}
        if not force and cached and (time.time() - last_check) < CHECK_INTERVAL:
            out = dict(cached)
            out["cached"] = True
            return out
        try:
            remote = self._remote()
        except UpdateError as exc:
            with self._lock:
                self._data["lastCheck"] = time.time()
                self._data["lastResult"] = {"ok": False, "configured": True,
                                            "hasUpdate": False, "error": str(exc)}
                self.save()
            return {"ok": False, "configured": True, "hasUpdate": False, "error": str(exc)}
        latest = remote.get("version") or ""
        has = is_newer(latest, self.current) and latest != skipped
        result = {
            "ok": True,
            "configured": True,
            "hasUpdate": bool(has),
            "current": self.current,
            "latest": latest,
            "date": remote.get("date") or "",
            "notes": remote.get("notes") or "",
            "pageUrl": remote.get("pageUrl") or "",
            "asset": remote.get("asset"),
            "source": remote.get("source") or "",
            "skipped": skipped if latest and latest == skipped else "",
            "checkedAt": time.time(),
            "checkedText": time.strftime("%H:%M", time.localtime()),
            "message": ("发现新版本 v" + latest) if has else (
                ("这个版本你选了跳过" if latest == skipped else "已经是最新版本")),
        }
        with self._lock:
            self._data["lastCheck"] = time.time()
            self._data["lastResult"] = result
            self.save()
        return dict(result, cached=False)

    def pill(self):
        """给 /api/state 的轻量摘要，不联网。"""
        with self._lock:
            last = dict(self._data["lastResult"])
            prefs = self.prefs()
        return {
            "configured": prefs["configured"],
            "hasUpdate": bool(last.get("hasUpdate")),
            "latest": last.get("latest") or "",
            "current": self.current,
            "lastCheck": prefs["lastCheck"],
            "autoCheck": prefs["autoCheck"],
            "error": last.get("error") or "",
            "download": self.progress(),
        }

    # ------------------------------------------------------------ 下载
    def progress(self):
        with self._dl_lock:
            d = dict(self._dl)
        if d["total"]:
            d["percent"] = max(0, min(100, int(d["received"] * 100 / d["total"])))
        d["receivedText"] = _human(d["received"])
        d["totalText"] = _human(d["total"]) if d["total"] else ""
        return d

    def download(self):
        with self._lock:
            last = dict(self._data["lastResult"])
        asset = (last.get("asset") or {}) if isinstance(last, dict) else {}
        url = (asset or {}).get("url") or ""
        if not last.get("hasUpdate"):
            return {"ok": False, "error": "当前没有可下载的新版本"}
        if not url:
            return {"ok": False, "error": "这个版本没提供安装包，只能去发布页手动下载"}
        with self._dl_lock:
            if self._dl["state"] == "downloading":
                return {"ok": True, "progress": self.progress()}
            version = last.get("latest") or "new"
            name = (asset.get("name") or "setup.exe").replace("/", "_").replace("\\", "_")
            folder = os.path.join(self.update_dir, re.sub(r"[^\w.-]", "_", version))
            os.makedirs(folder, exist_ok=True)
            self._dl = {"state": "downloading", "received": 0, "total": int(asset.get("size") or 0),
                        "percent": 0, "version": version, "name": name, "error": "",
                        "path": "", "startedAt": time.time()}
        threading.Thread(target=self._download_worker, args=(url, folder, name,
                                                            (asset.get("sha256") or "")),
                         daemon=True).start()
        return {"ok": True, "progress": self.progress()}

    def _download_worker(self, url, folder, name, sha256):
        dest = os.path.join(folder, name)
        part = dest + ".part"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            digest = hashlib.sha256()
            got = 0
            with urllib.request.urlopen(req, timeout=25) as r, open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                with self._dl_lock:
                    if total:
                        self._dl["total"] = total
                while True:
                    chunk = r.read(64 * 1024)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > MAX_DOWNLOAD:
                        raise UpdateError("安装包超过 400MB，已中止")
                    f.write(chunk)
                    digest.update(chunk)
                    with self._dl_lock:
                        self._dl["received"] = got
                        if not self._dl["total"]:
                            self._dl["total"] = got
            if os.path.getsize(part) < 1024:
                raise UpdateError("下载到的文件太小，可能不是安装包")
            real = digest.hexdigest()
            if sha256:
                if real.lower() != sha256.lower():
                    raise UpdateError("校验失败（sha256 对不上），已丢弃这次下载")
            with self._dl_lock:
                self._dl["sha256"] = real
            os.replace(part, dest)
            with self._dl_lock:
                self._dl.update({"state": "done", "path": dest, "received": got,
                                 "total": got, "percent": 100})
        except Exception as exc:
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
            with self._dl_lock:
                self._dl.update({"state": "error", "error": str(exc)})

    # ------------------------------------------------------------ 安装
    def _exe_from_zip(self, zip_path):
        folder = zip_path + ".unpack"
        if os.path.isdir(folder):
            shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                target = os.path.normpath(os.path.join(folder, info.filename))
                if not target.startswith(os.path.abspath(folder)):
                    continue
                if info.is_dir():
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        found = []
        for base, _dirs, files in os.walk(folder):
            for f in files:
                if _pick_exe(f):
                    p = os.path.join(base, f)
                    found.append((os.path.getsize(p), p))
        if not found:
            raise UpdateError("安装包里没有 exe")
        found.sort(reverse=True)
        return found[0][1]

    def install(self):
        if not getattr(sys, "frozen", False):
            return {"ok": False, "error": "源码模式不自动替换：拉一下最新代码再打包就行"}
        prog = self.progress()
        if prog.get("state") != "done" or not prog.get("path"):
            return {"ok": False, "error": "安装包还没下载完"}
        try:
            src = prog["path"]
            if src.lower().endswith(".zip"):
                src = self._exe_from_zip(src)
            target = os.path.abspath(sys.executable)
            if not os.path.isfile(src):
                raise UpdateError("安装包不见了，请重新下载")
            if os.path.getsize(src) < 1024 * 1024:
                raise UpdateError("安装包不完整，请重新下载")
            bat, err_file = self._write_updater(src, target)
            flags = 0
            if hasattr(subprocess, "DETACHED_PROCESS"):
                flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            subprocess.Popen(["cmd", "/c", bat], creationflags=flags, close_fds=True,
                             cwd=os.path.dirname(bat))
            threading.Timer(0.8, self._exit_for_update).start()
            return {"ok": True, "newExe": src, "target": target, "bat": bat,
                    "errorLog": err_file, "message": "正在关闭并安装，稍等几秒会自动打开新版本"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _exit_for_update(self):
        cb = self.on_exit
        try:
            if cb:
                cb()
        except Exception:
            pass
        try:
            os._exit(0)
        except Exception:
            pass

    @staticmethod
    def _short(path):
        """取 8.3 短路径（全 ASCII），cmd 就不会被中文路径或代码页坑到。"""
        if not path:
            return path
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024)
            if n and buf.value:
                return buf.value
        except Exception:
            pass
        return path

    def _write_updater(self, src, target):
        temp = os.environ.get("TEMP") or os.environ.get("TMP") or os.path.dirname(target)
        os.makedirs(temp, exist_ok=True)
        stamp = time.strftime("%Y%m%d%H%M%S")
        bat = os.path.join(temp, "PrintStation-update-%s.bat" % stamp)
        err_file = os.path.join(os.path.dirname(target), "update-error.txt")
        s_src, s_dst = self._short(src), self._short(target)
        s_err = self._short(err_file)
        # 备份名固定 ASCII，避免中文名在 bat 里再出现一次
        s_bak = os.path.join(os.path.dirname(s_dst), "PrintStation-prev.exe")
        pid = os.getpid()
        # 注意：bat 里的 %VAR% 是 cmd 的变量，跟 Python 格式化会打架，
        # 所以整段用 f-string 拼，别用 % 运算符
        lines = [
            "@echo off",
            "chcp 936 >nul 2>&1",
            "setlocal",
            f"set SRC={s_src}",
            f"set DST={s_dst}",
            f"set BAK={s_bak}",
            f"set ERR={s_err}",
            "rem wait until the old process is gone",
            ":wait",
            f'tasklist /FI "PID eq {pid}" 2>nul | find /I "{pid}" >nul',
            "if not errorlevel 1 (",
            "  ping -n 2 127.0.0.1 >nul",
            "  goto wait",
            ")",
            'if exist "%DST%" copy /y "%DST%" "%BAK%" >nul 2>&1',
            'copy /y "%SRC%" "%DST%" >nul 2>&1',
            "if errorlevel 1 goto fail",
            'start "" "%DST%"',
            'del "%~f0" >nul 2>&1',
            "exit /b 0",
            ":fail",
            f'echo {time.strftime("%Y-%m-%d %H:%M:%S")} > "%ERR%"',
            'echo Update failed: app still running or folder is read-only. >> "%ERR%"',
            'start "" "%DST%"',
            'del "%~f0" >nul 2>&1',
            "exit /b 1",
            "",
        ]
        # cmd 读 bat 是按当前代码页解析的：短名成功时是全 ASCII，怎么存都行；
        # 拿不到 8.3 短名（Win10/11 常关闭生成）就只能用 GBK 存 + 开头 chcp 936
        text = "\n".join(lines)
        try:
            text.encode("ascii")
            enc = "ascii"
        except UnicodeEncodeError:
            try:
                text.encode("gbk")
                enc = "gbk"
            except UnicodeEncodeError:
                raise UpdateError("程序路径里有 GBK 表示不了的字符，自动安装做不了："
                                  "请手动把下载好的 exe 覆盖过去")
        with open(bat, "w", encoding=enc, newline="\r\n") as f:
            f.write(text)
        return bat, err_file
