# -*- coding: utf-8 -*-
"""把一个版本打包成可以直接发给别人的发行包，并先做一遍隐私扫描。

    python tools/export_release.py --repo owner/repo

产出：
    release/v<版本>/                      组装好的目录（exe、说明、示例、version.json）
    release/PrintStation-v<版本>-win64.zip
    release/v<版本>-privacy-check.md      隐私扫描报告（PASS 才建议发）

刻意不打包：data/、dist/data/、.cache/、update/、build/、releases/、dist/*.log、
print-station.log、tools/、tests/、__pycache__、*.spec —— 这些里面全是本机的
预设、打印过的文件路径、默认目录、转换缓存和构建中间产物。

隐私扫描做两件事：
1. 拿本机真实数据（默认目录、打印机名、会话/日志里的文件路径、系统用户名、家目录）
   当关键词，在将发布的所有文本文件和 exe 二进制里找
2. 找通用的本机痕迹（workbuddy、ProgramData、盘符目录名）
命中任何一条就 FAIL，并打印命中的文件与关键词，不发包。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENCODINGS = ("utf-8", "gbk", "utf-16-le")
# 通用痕迹：出现在 exe/文档里就说明带了本机环境
GENERIC = ["workbuddy", "ProgramData\\workbuddy", "AppData\\Local\\Temp\\PrintStation"]
MIN_LEN = 4


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def app_meta():
    """从 server.py 里读版本号与日期，避免两处对不上。"""
    src = read_text(os.path.join(ROOT, "server.py"))
    ver = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', src)
    date = re.search(r'APP_DATE\s*=\s*"([^"]+)"', src)
    return (ver.group(1) if ver else "0.0.0"), (date.group(1) if date else "")


def version_notes(ver):
    """从 VERSION.md 抽出这一版的说明，去掉 markdown 粗体标记。"""
    path = os.path.join(ROOT, "VERSION.md")
    if not os.path.exists(path):
        return ""
    text = read_text(path)
    m = re.search(r"^##\s*v?%s\b.*?$(.*?)(?=^##\s|\Z)" % re.escape(ver), text, re.S | re.M)
    if not m:
        return ""
    body = m.group(1).strip()
    body = body.replace("**", "").replace("`", "")
    body = re.sub(r"^(新增|修复|说明)$", r"\1：", body, flags=re.M)
    body = "\n".join(line.rstrip() for line in body.splitlines())
    return re.sub(r"\n{3,}", "\n\n", body).strip()


def sensitive_keywords():
    """把本机真实数据变成"绝不能出现在发行包里"的关键词。"""
    words = []

    def add(label, value):
        value = str(value or "").strip().strip('"')
        if len(value) < MIN_LEN:
            return
        if any(value == w[1] for w in words):
            return
        words.append((label, value))

    home = os.path.expanduser("~")
    add("家目录", home)
    add("系统用户名", os.environ.get("USERNAME") or os.path.basename(home))
    add("系统用户名(小写)", (os.environ.get("USERNAME") or "").lower())

    for base in (os.path.join(ROOT, "dist", "data"), os.path.join(ROOT, "data")):
        if not os.path.isdir(base):
            continue
        # 预设里的打印机名
        try:
            pj = json.loads(read_text(os.path.join(base, "presets.json")))
            for p in pj.get("presets") or []:
                add("预设里的打印机", p.get("printer"))
                # 预设备注是产品自带的默认文案（不是用户写的东西），不算隐私
        except Exception:
            pass
        # 默认目录
        try:
            uj = json.loads(read_text(os.path.join(base, "ui.json")))
            add("默认目录", uj.get("defaultDir"))
        except Exception:
            pass
        # 上次清单里的文件路径
        try:
            sj = json.loads(read_text(os.path.join(base, "session.json")))
            for f in sj.get("files") or []:
                p = f.get("path") or ""
                add("上次清单路径", p)
                add("上次清单目录", os.path.dirname(p))
        except Exception:
            pass
        # 打印日志里的文件路径
        try:
            hj = json.loads(read_text(os.path.join(base, "history.json")))
            for r in hj.get("records") or []:
                for f in r.get("files") or []:
                    p = f.get("path") or ""
                    add("日志里的路径", p)
                    add("日志里的目录", os.path.dirname(p))
        except Exception:
            pass
    for g in GENERIC:
        add("本机通用痕迹", g)
    return words


def scan_bytes(data, words):
    hits = []
    for label, word in words:
        for enc in ENCODINGS:
            try:
                needle = word.encode(enc)
            except Exception:
                continue
            if needle and needle in data:
                hits.append((label, word, enc))
                break
    return hits


def iter_files(top):
    for base, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d not in ("__pycache__",)]
        for name in files:
            yield os.path.join(base, name)


def write_usage(path, ver, repo):
    text = u"""批量打印工作台 v%s
======================================

免安装，双击 PrintStation-v%s.exe 就能用。
启动后浏览器会自动打开界面；用完点界面右上角「退出」。

重要：先新建一个文件夹，把 exe 放进去再打开
  软件运行时会在 exe 所在目录生成这些文件/文件夹：
    data\\            预设、纸张偏好、打印日志、上次清单
    .cache\\          转换缓存和临时文件（会自动清理）
    update\\          下载的更新包（会自动清理）
    print-station.log  运行日志
  建议单独新建一个文件夹（例如 D:\批量打印工作台），把 exe 放进去再双击运行，
  不要直接放在桌面或下载目录里，免得这些文件散落各处。
  整个文件夹可以整体拷走/备份；不用了直接删除整个文件夹即可。

第一次打开 Windows 可能提示「已保护你的电脑」：
点「更多信息」→「仍要运行」即可。程序没有安装任何服务，
只是在本机开一个 127.0.0.1 的网页界面。

数据存在哪
  预设、纸张偏好、打印日志、上次清单都在程序同目录的 data\\ 里，
  换机器时把这个目录一起拷走，预设就跟着走了。

能打印什么
  PDF、Word、Excel、PPT、图片；文件夹可整包勾选，zip/7z 能解压预览后挑 PDF。
  Word/Excel/PPT 需要本机装有 Office 或 WPS，PDF 与图片不需要。

检查更新
  右上角显示版本号的按钮就是入口，有新版本会变成琥珀色。
  下载完点「立即重启并安装」即可；安装前会把旧版备份成
  PrintStation-prev.exe，出问题改回原名就能回退。

更新源（可选）
  在「更新设置」里填 GitHub 仓库（owner/repo）或自建的 version.json 地址。
%s
更详细的说明见 README.md。
""" % (ver, ver, ("  当前默认：https://github.com/%s" % repo) if repo else "")
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(text)


def main():
    ap = argparse.ArgumentParser(description="导出可分发版本（含隐私扫描）")
    ap.add_argument("--repo", default=os.environ.get("PRINTSTATION_UPDATE_REPO", ""),
                    help="GitHub 仓库 owner/repo，用来拼 version.json 里的下载地址")
    ap.add_argument("--version", default="", help="默认读 server.py 的 APP_VERSION")
    ap.add_argument("--exe", default="", help="默认 dist/批量打印工作台.exe")
    ap.add_argument("--out", default=os.path.join(ROOT, "release"))
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--skip-examples", action="store_true")
    args = ap.parse_args()

    ver, date = app_meta()
    ver = args.version or ver
    exe = args.exe or os.path.join(ROOT, "dist", "批量打印工作台.exe")
    out = os.path.abspath(args.out)
    stage = os.path.join(out, "v%s" % ver)
    exe_name = "PrintStation-v%s.exe" % ver

    if not os.path.isfile(exe):
        print("找不到 exe：%s\n先跑一遍打包exe.bat" % exe)
        return 2
    print("导出 %s v%s（%s）" % ("PrintStation", ver, date))

    # ---------------------------------------------------------- 1. 组装
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    os.makedirs(stage)
    shutil.copy2(exe, os.path.join(stage, exe_name))
    for name in ("README.md", "VERSION.md"):
        src = os.path.join(ROOT, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(stage, name))
    lic = os.path.join(ROOT, "LICENSE")
    if os.path.exists(lic):
        shutil.copy2(lic, os.path.join(stage, "LICENSE"))
    write_usage(os.path.join(stage, "使用说明.txt"), ver, args.repo)
    if not args.skip_examples and os.path.isdir(os.path.join(ROOT, "examples")):
        shutil.copytree(os.path.join(ROOT, "examples"), os.path.join(stage, "examples"))

    # version.json：自建更新源直接拿它，GitHub Release 也会带上
    tag = "v%s" % ver
    exe_sha = sha256_file(os.path.join(stage, exe_name))
    asset_url = ""
    page_url = ""
    if args.repo:
        asset_url = "https://github.com/%s/releases/download/%s/%s" % (args.repo, tag, exe_name)
        page_url = "https://github.com/%s/releases/tag/%s" % (args.repo, tag)
    version_json = {
        "code": "PrintStation",
        "version": ver,
        "date": date,
        "notes": version_notes(ver),
        "pageUrl": page_url,
        "asset": {
            "name": exe_name,
            "url": asset_url,
            "size": os.path.getsize(os.path.join(stage, exe_name)),
            "sha256": exe_sha,
        },
    }
    vj_path = os.path.join(stage, "version.json")
    with open(vj_path, "w", encoding="utf-8") as f:
        json.dump(version_json, f, ensure_ascii=False, indent=1)

    # ---------------------------------------------------------- 2. 隐私扫描
    words = sensitive_keywords()
    findings = []
    scanned = 0
    for path in iter_files(stage):
        rel = os.path.relpath(path, stage)
        with open(path, "rb") as f:
            data = f.read()
        scanned += 1
        for label, word, enc in scan_bytes(data, words):
            findings.append((rel, label, word, enc))
    # 源码里的 web 资源会进 exe，exe 已扫过；这里再扫一遍 web/ 与 engine/ 的文本，
    # 防止将来有人把路径写死在界面或脚本里
    for folder in ("web", "engine", "tools"):
        base = os.path.join(ROOT, folder)
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            p = os.path.join(base, name)
            if name == "export_release.py":
                continue      # 扫描器自己的关键词表里有这些词，别自指
            if not os.path.isfile(p) or not name.lower().endswith(
                    (".js", ".css", ".html", ".py", ".json", ".md")):
                continue
            with open(p, "rb") as f:
                data = f.read()
            for label, word, enc in scan_bytes(data, words):
                findings.append((os.path.join(folder, name), label, word, enc))

    report = ["# v%s 发行包隐私扫描" % ver, "",
              "扫描时间：%s" % __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
              "扫描对象：发行目录 %d 个文件 + web/engine/tools 源码" % scanned,
              "关键词：%d 条（系统用户名、家目录、默认目录、打印机名、会话/日志路径、本机痕迹）"
              % len(words), ""]
    if findings:
        report.append("## 结果：FAIL（发现 %d 处）" % len(findings))
        report.append("")
        report.append("| 文件 | 类别 | 命中内容 | 编码 |")
        report.append("|---|---|---|---|")
        for rel, label, word, enc in findings[:60]:
            report.append("| %s | %s | `%s` | %s |" % (rel, label, word.replace("|", "\\|"), enc))
        report.append("")
        report.append("> 这些内容不能出现在给别人用的包里。清掉后重新导出。")
        ok = False
    else:
        report.append("## 结果：PASS")
        report.append("")
        report.append("发行包（含 exe 二进制的字节级扫描）里没有出现：")
        report.append("系统用户名、家目录、默认目录、打印机名、")
        report.append("上次清单/打印日志里的任何文件路径，也没有构建机痕迹。")
        ok = True
    report_path = os.path.join(out, "v%s-privacy-check.md" % ver)
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")

    print("\n隐私扫描：%s（%d 个关键词 / %d 个文件）"
          % ("PASS" if ok else "FAIL", len(words), scanned))
    if findings:
        for rel, label, word, enc in findings[:12]:
            print("  ! %-28s %-12s %s (%s)" % (rel, label, word[:40], enc))
        print("  报告：%s" % report_path)
        return 1

    # ---------------------------------------------------------- 3. 校验文件 + 压缩
    sums = []
    for name in sorted(os.listdir(stage)):
        p = os.path.join(stage, name)
        if os.path.isfile(p):
            sums.append("%s  %s" % (sha256_file(p), name))
    with open(os.path.join(stage, "SHA256SUMS.txt"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(sums) + "\n")

    zip_path = ""
    if not args.no_zip:
        zip_path = os.path.join(out, "PrintStation-v%s-win64.zip" % ver)
        if os.path.exists(zip_path):
            os.remove(zip_path)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for path in iter_files(stage):
                zf.write(path, os.path.relpath(path, stage))

    print("\n发行目录：%s" % stage)
    for line in sums:
        print("  " + line)
    if zip_path:
        print("压缩包：%s（%.1f MB）" % (zip_path, os.path.getsize(zip_path) / 1048576.0))
    print("隐私报告：%s" % report_path)
    if not args.repo:
        print("\n提示：没给 --repo，version.json 里的下载地址是空的。"
              "要发 GitHub 就用 --repo owner/repo 重跑一次。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
