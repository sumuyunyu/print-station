# -*- coding: utf-8 -*-
"""把导出的版本发到 GitHub Release。

    python tools/publish_release.py --repo owner/repo            # 正式发布
    python tools/publish_release.py --repo owner/repo --draft     # 先存草稿
    python tools/publish_release.py --repo owner/repo --dry-run   # 只打印命令

前提：装好 GitHub CLI（gh）并 `gh auth login` 过一次。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_text(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def app_version():
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', read_text(os.path.join(ROOT, "server.py")))
    return m.group(1) if m else ""


def release_notes(ver):
    text = read_text(os.path.join(ROOT, "VERSION.md"))
    m = re.search(r"^##\s*v?%s\b.*?$(.*?)(?=^##\s|\Z)" % re.escape(ver), text, re.S | re.M)
    body = (m.group(1) if m else "").strip()
    head = "JXY 批量打印工作台 v%s\n\n" % ver
    tail = ("\n\n---\n下载后解压即可用，无需安装。\n"
            "首次运行如遇 SmartScreen 提示，点「更多信息 → 仍要运行」。\n"
            "程序内置更新检查，之后的新版本会在界面右上角提示。\n")
    return head + (body or "本次更新详见 VERSION.md。") + tail


def run(cmd, dry):
    printable = " ".join('"%s"' % c if " " in str(c) else str(c) for c in cmd)
    print(("  [dry-run] " if dry else "  $ ") + printable)
    if dry:
        return 0
    return subprocess.call(cmd)


def main():
    ap = argparse.ArgumentParser(description="发布到 GitHub Release")
    ap.add_argument("--repo", default=os.environ.get("PRINTSTATION_UPDATE_REPO", ""),
                    help="owner/repo，必填")
    ap.add_argument("--version", default="", help="默认读 server.py")
    ap.add_argument("--dir", default=os.path.join(ROOT, "release"))
    ap.add_argument("--draft", action="store_true")
    ap.add_argument("--prerelease", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ver = args.version or app_version()
    if not args.repo or "/" not in args.repo:
        print("缺 --repo owner/repo（例如 --repo jxy/print-station）")
        return 2
    tag = "v%s" % ver
    stage = os.path.join(os.path.abspath(args.dir), tag)

    exe = os.path.join(stage, "JXY-PrintStation-%s.exe" % tag)
    zpath = os.path.join(os.path.abspath(args.dir), "JXY-PrintStation-%s-win64.zip" % tag)
    vjson = os.path.join(stage, "version.json")
    sums = os.path.join(stage, "SHA256SUMS.txt")
    missing = [p for p in (exe, vjson) if not os.path.isfile(p)]
    if missing:
        print("缺文件，先跑 tools/export_release.py：\n  " + "\n  ".join(missing))
        return 2
    files = [p for p in (exe, zpath, vjson, sums) if os.path.isfile(p)]

    gh = shutil.which("gh")
    if not gh:
        print("没装 GitHub CLI。装好并 gh auth login 后再来，或者手动在网页上传：")
        for p in files:
            print("  " + p)
        return 2
    if not args.dry_run:
        if subprocess.call([gh, "auth", "status"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL) != 0:
            print("gh 还没登录，先跑一次：gh auth login")
            return 2

    # 版本一致性提醒：version.json 里的地址必须指向这个 repo
    try:
        data = json.loads(read_text(vjson))
        url = ((data.get("asset") or {}).get("url") or "")
        if url and args.repo not in url:
            print("注意：version.json 里的下载地址指向 %s，和 --repo %s 不一致。"
                  "建议用 --repo %s 重新导出。" % (url, args.repo, args.repo))
    except Exception:
        pass

    notes_file = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                            encoding="utf-8", newline="\n")
    notes_file.write(release_notes(ver))
    notes_file.close()

    title = "JXY-PrintStation v%s" % ver
    create = [gh, "release", "create", tag, "--repo", args.repo, "--title", title,
              "--notes-file", notes_file.name]
    if args.draft:
        create.append("--draft")
    if args.prerelease:
        create.append("--prerelease")
    create += files

    existing = 0
    if not args.dry_run:
        existing = subprocess.call([gh, "release", "view", tag, "--repo", args.repo],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print("发布 %s → %s" % (tag, args.repo))
    if existing == 0:
        # 已存在这个 tag：只覆盖附件，不动说明
        code = run([gh, "release", "upload", tag, "--repo", args.repo, "--clobber"] + files,
                   args.dry_run)
    else:
        code = run(create, args.dry_run)
    try:
        os.unlink(notes_file.name)
    except Exception:
        pass

    if code != 0:
        print("发布失败（gh 退出码 %d）" % code)
        return code
    print("\n完成：https://github.com/%s/releases/tag/%s" % (args.repo, tag))
    if not args.draft:
        print("已装旧版的用户下次打开软件（或点右上角版本号）就会看到 %s 的提示。" % tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
