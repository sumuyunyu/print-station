# -*- coding: utf-8 -*-
"""用 CDP 驱动无头 Chrome 核对界面（截图 + 点击），不依赖任何第三方库。

用法：python tools/verify_ui.py [--port 8790] [--out .cache/shots]
浏览器起来后按步骤操作，截图落到 out 目录，最后自己关掉 Chrome。
"""
import argparse
import base64
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
DBG_PORT = 9333


# ----------------------------------------------------------------- 极简 WebSocket
class WS(object):
    def __init__(self, url, timeout=25):
        assert url.startswith("ws://"), url
        rest = url[len("ws://"):]
        hostport, path = rest.split("/", 1)
        host, port = hostport.split(":")
        self.s = socket.create_connection((host, int(port)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n" % (path, hostport, key))
        self.s.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise IOError("握手失败")
            buf += chunk
        if b"101" not in buf.split(b"\r\n")[0]:
            raise IOError("WebSocket 握手被拒: %r" % buf.split(b"\r\n")[0])
        self._id = 0

    def _send_frame(self, data):
        mask = os.urandom(4)
        n = len(data)
        head = b"\x81"
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.s.sendall(head + mask + masked)

    def _recv_exact(self, n):
        out = b""
        while len(out) < n:
            chunk = self.s.recv(n - len(out))
            if not chunk:
                raise IOError("连接已关闭")
            out += chunk
        return out

    def _recv_frame(self):
        b1, b2 = self._recv_exact(2)
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._recv_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._recv_exact(8))[0]
        payload = self._recv_exact(ln)
        op = b1 & 0x0F
        if op == 0x8:
            raise IOError("对端关闭")
        return payload

    def call(self, method, params=None, timeout=25):
        self._id += 1
        mid = self._id
        self._send_frame(json.dumps({"id": mid, "method": method,
                                     "params": params or {}}).encode())
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(self._recv_frame().decode("utf-8", "replace"))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("%s -> %s" % (method, msg["error"]))
                return msg.get("result") or {}
        raise TimeoutError(method)

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


# ----------------------------------------------------------------- 浏览器控制
class Browser(object):
    def __init__(self, profile, width=1440, height=900, port=DBG_PORT):
        self.port = port
        self.proc = None
        exe = next((p for p in CHROME_CANDIDATES if os.path.exists(p)), None)
        if not exe:
            raise RuntimeError("没找到 Chrome")
        os.makedirs(profile, exist_ok=True)
        self.proc = subprocess.Popen([
            exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--hide-scrollbars", "--window-size=%d,%d" % (width, height),
            "--remote-debugging-port=%d" % port,
            "--user-data-dir=%s" % profile, "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.ws = None
        self.target_id = ""
        self._wait_devtools()

    def _wait_devtools(self, timeout=25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/json/version" % self.port, timeout=1) as r:
                    json.loads(r.read())
                return
            except Exception:
                time.sleep(0.3)
        raise TimeoutError("Chrome 调试端口没起来")

    def new_page(self, url):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/json/new?%s" % (self.port, urllib.parse.quote(url, safe="")),
            method="PUT")
        with urllib.request.urlopen(req, timeout=10) as r:
            info = json.loads(r.read())
        self.target_id = info["id"]
        self.ws = WS(info["webSocketDebuggerUrl"])
        self.ws.call("Page.enable")
        self.ws.call("Runtime.enable")
        return info

    def goto(self, url, wait_expr="document.readyState==='complete'", timeout=20):
        self.ws.call("Page.navigate", {"url": url})
        self.wait(wait_expr, timeout)

    def eval(self, expr, timeout=20):
        r = self.ws.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            raise RuntimeError("JS 异常: %s" % json.dumps(r["exceptionDetails"], ensure_ascii=False)[:400])
        return (r.get("result") or {}).get("value")

    def wait(self, expr, timeout=20, interval=0.25):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                v = self.eval(expr)
                if v:
                    return v
                last = v
            except Exception as exc:
                last = exc
            time.sleep(interval)
        raise TimeoutError("等待超时: %s (最后值 %r)" % (expr, last))

    def shot(self, path):
        data = self.ws.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
        raw = base64.b64decode(data["data"])
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
        return path

    def click(self, selector, wait=0.35):
        ok = self.eval("(() => { const el = document.querySelector(%s);"
                       " if (!el) return false; el.click(); return true; })()" % json.dumps(selector))
        if not ok:
            raise RuntimeError("点不到元素: %s" % selector)
        time.sleep(wait)

    def close(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        try:
            if self.target_id:
                urllib.request.urlopen("http://127.0.0.1:%d/json/close/%s"
                                       % (self.port, self.target_id), timeout=3).read()
        except Exception:
            pass
        try:
            if self.proc:
                self.proc.terminate()
                self.proc.wait(timeout=6)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def api(path, body=None):
    """在页面里用 fetch 调接口（页面里的 post() 在闭包里，外部拿不到）。

    注意 body 必须是 JSON **字符串**；直接塞对象会变成 "[object Object]"，服务端解析成空字典，
    接口会静默成功但什么都没改。
    """
    payload = json.dumps(body if body is not None else {}, ensure_ascii=False)
    return ("(async () => { const r = await fetch(%s, {method: 'POST',"
            " headers: {'Content-Type': 'application/json'}, body: %s});"
            " return r.ok; })()" % (json.dumps(path), json.dumps(payload, ensure_ascii=False)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), ".cache", "shots"))
    args = ap.parse_args()

    base = "http://127.0.0.1:%d/" % args.port
    out = args.out
    profile = os.path.join(os.path.dirname(out), "chrome-prof")
    examples = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")
    b = Browser(profile)
    log = []
    try:
        b.new_page(base)
        b.wait("document.readyState==='complete' && !!document.getElementById('fileCount')", 25)
        time.sleep(0.6)
        log.append("版本副标题: %s" % b.eval("document.getElementById('brandSub').innerText"))
        log.append("标题: %s" % b.eval("document.title"))

        # 清空会话与默认目录，先落到一个"0 文件"的页面，避免旧页面的 beforeunload 把清单又写回来
        b.goto(base)
        b.wait("document.readyState==='complete' && !!document.getElementById('fileCount')", 20)
        time.sleep(0.9)
        if not b.eval("document.getElementById('btnClear').disabled"):
            b.click("#btnClear", wait=0.2)
        b.eval(api("/api/session/clear"))
        b.eval(api("/api/prefs", {"defaultDir": ""}))
        time.sleep(1.4)   # 等页面里 800ms 的保存 debounce 落完，再看真实结果
        log.append("干净页 session: %s / 文件数: %s" % (
            b.eval("fetch('/api/state').then(r=>r.json()).then(d=>d.session.count)"),
            b.eval("document.getElementById('fileCount').textContent")))

        # 设默认目录 -> 下一次加载自动载入 5 个文件（同时会存一份"上次清单"）
        b.eval(api("/api/prefs", {"defaultDir": examples}))
        b.goto(base)
        b.wait("document.getElementById('fileCount').textContent !== '0'", 25, interval=0.4)
        time.sleep(1.2)
        log.append("默认目录载入: %s 个文件 / %s" % (
            b.eval("document.getElementById('fileCount').textContent"),
            b.eval("document.getElementById('scanInfo').textContent")))
        log.append("预设首张是否收藏项: %s" % b.eval(
            "(document.querySelector('#presetList .preset-card').dataset.id === "
            "document.querySelector('#presetList .pc-star.on')?.closest('.preset-card').dataset.id)"))
        b.shot(os.path.join(out, "11-work-compact-off.png"))

        # 重新加载：有上次清单 -> 不自动载入默认目录，出现恢复按钮
        b.goto(base)
        b.wait("!!document.getElementById('btnRestore')", 20, interval=0.3)
        time.sleep(0.6)
        log.append("重开后文件数: %s / 恢复按钮: %s / 文案: %s" % (
            b.eval("document.getElementById('fileCount').textContent"),
            b.eval("!document.getElementById('btnRestore').hidden"),
            b.eval("document.getElementById('btnRestore').innerText")))
        b.shot(os.path.join(out, "12-restore-hint.png"))

        # 点恢复
        b.click("#btnRestore", wait=1.2)
        log.append("恢复后文件数: %s / 勾选: %s" % (
            b.eval("document.getElementById('fileCount').textContent"),
            b.eval("document.querySelectorAll('#fileList tbody input[type=checkbox]:checked').length")))

        # 每行预设下拉：把第一个文件单独设为「发票 · 发票new 纵向」
        info = json.loads(urllib.request.urlopen(base + "api/state", timeout=5).read())
        invoice = next((p for p in info["presets"] if "发票" in p["name"]), None)
        if invoice:
            b.eval("(() => { const s = document.querySelector('#fileList tbody select[data-role=fp]');"
                   " s.value = %s; s.dispatchEvent(new Event('change')); return s.value; })()"
                   % json.dumps(invoice["id"]))
            time.sleep(0.3)
            log.append("独立预设后摘要: %s" % b.eval(
                "document.getElementById('summary').innerText.replace(/\\n/g,' | ')"))
        log.append("预设列数: %s" % b.eval("document.querySelectorAll('#fileList tbody select[data-role=fp]').length"))
        b.shot(os.path.join(out, "13-per-file-preset.png"))

        # 紧凑模式
        b.click("#btnCompact", wait=0.5)
        log.append("紧凑态: %s / 面板类: %s" % (
            b.eval("document.getElementById('btnCompact').innerText"),
            b.eval("document.getElementById('presetsPanel').className")))
        b.shot(os.path.join(out, "14-compact.png"))

        # 拖拽分隔条调宽度
        w0 = b.eval("document.getElementById('presetsPanel').style.width")
        b.eval("(() => { const s = document.getElementById('presetSizer');"
               " const r = s.getBoundingClientRect();"
               " s.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,clientX:r.left+6,clientY:r.top+60}));"
               " window.dispatchEvent(new MouseEvent('mousemove',{clientX:r.left-90,clientY:r.top+60}));"
               " window.dispatchEvent(new MouseEvent('mouseup',{bubbles:true})); return true; })()")
        time.sleep(0.4)
        log.append("拖拽宽度: %s -> %s" % (w0, b.eval("document.getElementById('presetsPanel').style.width")))
        b.shot(os.path.join(out, "15-width.png"))
        b.eval("document.getElementById('presetSizer').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}))")

        # 文件浏览器刷新按钮
        b.click("#btnBrowse", wait=0.9)
        b.wait("document.querySelectorAll('#brBody .br-item').length > 0", 15)
        log.append("刷新按钮存在: %s" % b.eval("!!document.getElementById('brRefresh')"))
        b.click("#brRefresh", wait=1.0)
        log.append("刷新后条目: %s / toast: %s" % (
            b.eval("document.querySelectorAll('#brBody .br-item.file').length"),
            b.eval("document.getElementById('toast').innerText")))
        b.shot(os.path.join(out, "16-browser-refresh.png"))
        b.eval("document.getElementById('browserDlg').close()")

        # 底部按钮尺寸
        log.append("预览按钮: %s" % b.eval(
            "(() => { const r = document.getElementById('btnPreview').getBoundingClientRect();"
            " return Math.round(r.width)+'x'+Math.round(r.height); })()"))
        b.shot(os.path.join(out, "17-footer.png"))

        # 演练一次，日志里应带每个文件的预设名
        b.eval("document.getElementById('chkDryRun').checked = true")
        b.eval("(() => { const c = document.getElementById('chkAll'); if (!c.checked) c.click(); return c.checked; })()")
        time.sleep(0.3)
        b.click("#btnPrint", wait=0.6)
        b.shot(os.path.join(out, "18-confirm.png"))
        log.append("确认框独立预设行: %s" % b.eval(
            "Array.from(document.querySelectorAll('#confirmList li')).map(li=>li.innerText.replace(/\\n/g,' ')).join(' ; ')"))
        b.click("#btnConfirmGo")
        b.wait("document.getElementById('jobOverlay').classList.contains('show')", 20)
        b.wait("document.getElementById('btnCloseJob').disabled === false", 180, interval=0.7)
        log.append("任务: %s" % b.eval("document.getElementById('jobTitle').innerText + ' | ' + "
                                  "document.getElementById('jobStats').innerText.replace(/\\n/g,' ')"))
        b.eval("document.getElementById('jobOverlay').classList.remove('show')")
        b.eval("document.querySelector('.tab[data-tab=\"history\"]').click()")
        b.wait("document.querySelectorAll('#historyList .hist-rec').length > 0", 15)
        b.click("#historyList .hist-rec .hist-head", wait=0.5)
        log.append("日志每文件预设标签: %s" % b.eval(
            "Array.from(document.querySelectorAll('#historyList .hf-preset')).map(e=>e.innerText)"))
        b.shot(os.path.join(out, "19-history-preset.png"))

        # 收尾：清测试数据
        b.eval(api("/api/history/clear"))
        b.eval(api("/api/session/clear"))
        b.eval(api("/api/prefs", {"defaultDir": ""}))
        b.eval(api("/api/prefs/layout", {"presetWidth": 372, "presetCompact": False}))
    finally:
        b.close()
        print("\n".join(log))
    return 0


if __name__ == "__main__":
    sys.exit(main())
