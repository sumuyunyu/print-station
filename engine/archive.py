# -*- coding: utf-8 -*-
"""压缩包列举与解压（zip / 7z / tar 系列 / rar 可选）。

只依赖标准库 + py7zr；rar 需要本机有 unrar/7z 时才可用（可选 rarfile）。
解压统一落到 .cache/unzip/<hash>/ 下，按"压缩包路径 + 大小 + 修改时间 + 选中项"做 hash，
同一批选择重复操作会复用已解压的结果。
"""
import hashlib
import os
import shutil
import tarfile
import time
import zipfile

ZIP_EXTS = (".zip",)
SEVEN_EXTS = (".7z",)
RAR_EXTS = (".rar",)
TAR_EXTS = (".tar", ".tgz", ".tar.gz", ".tbz", ".tbz2", ".tar.bz2", ".txz", ".tar.xz", ".gz", ".bz2", ".xz")

SKIP_NAMES = ("__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini")


class ArchiveError(Exception):
    pass


def archive_kind(path):
    """返回 'zip' / '7z' / 'rar' / 'tar'，不是压缩包返回 ''。"""
    low = (path or "").lower()
    for suffix, kind in ((".tar.gz", "tar"), (".tar.bz2", "tar"), (".tar.xz", "tar")):
        if low.endswith(suffix):
            return kind
    ext = os.path.splitext(low)[1]
    if ext in ZIP_EXTS:
        return "zip"
    if ext in SEVEN_EXTS:
        return "7z"
    if ext in RAR_EXTS:
        return "rar"
    if ext in TAR_EXTS:
        return "tar"
    return ""


def is_archive(path):
    return bool(archive_kind(path))


def _skip(name):
    parts = name.replace("\\", "/").split("/")
    return any(p in SKIP_NAMES or p.startswith("._") for p in parts if p) or not name.strip("/")


def _zip_display_name(info):
    """修正未标 UTF-8 的中文压缩包文件名（常见 GBK 编码）。"""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except Exception:
        return name
    for enc in ("gbk", "utf-8", "big5"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return name


def _entry(name, size, is_dir):
    ext = os.path.splitext(name)[1].lower()
    return {"name": name.replace("\\", "/"), "size": int(size or 0),
            "isDir": bool(is_dir), "ext": ext}


def list_entries(path):
    """列出压缩包内容：只返回文件条目（目录不单列）。

    返回 {"kind","entries":[...],"encrypted":bool}；条目 name 为包内相对路径。
    """
    kind = archive_kind(path)
    if not kind:
        raise ArchiveError("不是支持的压缩包格式")
    if not os.path.exists(path):
        raise ArchiveError("文件不存在")
    entries = []
    encrypted = False

    if kind == "zip":
        try:
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    name = _zip_display_name(info)
                    if _skip(name) or info.is_dir():
                        continue
                    if info.flag_bits & 0x1:
                        encrypted = True
                    entries.append(_entry(name, info.file_size, False))
        except zipfile.BadZipFile:
            raise ArchiveError("压缩包损坏或不是有效的 zip")
    elif kind == "7z":
        try:
            import py7zr
        except ImportError:
            raise ArchiveError("缺少 7z 支持库（py7zr），请重新安装")
        try:
            with py7zr.SevenZipFile(path, mode="r") as z:
                if z.needs_password():
                    encrypted = True
                for info in z.list():
                    name = info.filename
                    if _skip(name) or info.is_directory:
                        continue
                    entries.append(_entry(name, getattr(info, "uncompressed", 0), False))
        except ArchiveError:
            raise
        except Exception as exc:
            raise ArchiveError("读取 7z 失败：%s" % exc)
    elif kind == "rar":
        try:
            import rarfile
        except ImportError:
            raise ArchiveError("RAR 需要额外组件（rarfile + UnRAR），建议改用 7-Zip 解压后拖入")
        try:
            with rarfile.RarFile(path) as rf:
                if rf.needs_password():
                    encrypted = True
                for info in rf.infolist():
                    if _skip(info.filename) or info.isdir():
                        continue
                    entries.append(_entry(info.filename, info.file_size, False))
        except Exception as exc:
            raise ArchiveError("读取 RAR 失败：%s" % exc)
    else:  # tar 系列
        try:
            with tarfile.open(path, "r:*") as tf:
                for info in tf.getmembers():
                    if _skip(info.name) or info.isdir():
                        continue
                    entries.append(_entry(info.name, info.size, False))
        except Exception as exc:
            raise ArchiveError("读取 tar 失败：%s" % exc)

    entries.sort(key=lambda e: e["name"].lower())
    return {"kind": kind, "entries": entries, "encrypted": encrypted}


def _safe_join(outdir, name):
    name = str(name).replace("\\", "/").lstrip("/")
    parts = [p for p in name.split("/") if p not in ("", ".", "..")]
    return os.path.join(outdir, *parts)


def _batch_dir(root, path, names):
    try:
        st = os.stat(path)
        sig = "%s|%d|%d" % (os.path.abspath(path), st.st_size, int(st.st_mtime))
    except Exception:
        sig = os.path.abspath(path)
    sig += "|" + "|".join(sorted(names))
    h = hashlib.sha1(sig.encode("utf-8", "replace")).hexdigest()[:12]
    stem = os.path.splitext(os.path.basename(path))[0][:24] or "archive"
    return os.path.join(root, "%s_%s" % (stem, h))


def extract(path, names, root):
    """把选中的条目解到缓存目录，返回解出的文件绝对路径列表。"""
    kind = archive_kind(path)
    if not kind:
        raise ArchiveError("不是支持的压缩包格式")
    names = [n for n in (names or []) if n]
    if not names:
        raise ArchiveError("没有选择要解压的文件")
    outdir = os.path.abspath(_batch_dir(root, path, names))
    os.makedirs(outdir, exist_ok=True)

    if kind == "zip":
        with zipfile.ZipFile(path) as zf:
            by_name = {}
            for info in zf.infolist():
                if info.is_dir():
                    continue
                by_name[_zip_display_name(info)] = info
            for name in names:
                info = by_name.get(name)
                if not info:
                    continue
                dest = _safe_join(outdir, name)
                if not dest.lower().startswith(os.path.abspath(outdir).lower()):
                    continue
                os.makedirs(os.path.dirname(dest) or outdir, exist_ok=True)
                with zf.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 256)
    elif kind == "7z":
        import py7zr
        with py7zr.SevenZipFile(path, mode="r") as z:
            z.extract(path=outdir, targets=names)
    elif kind == "rar":
        import rarfile
        with rarfile.RarFile(path) as rf:
            for name in names:
                try:
                    rf.extract(name, outdir)
                except Exception:
                    continue
    else:
        with tarfile.open(path, "r:*") as tf:
            wanted = set(names)
            members = [m for m in tf.getmembers() if m.name in wanted and not m.isdir()]
            tf.extractall(outdir, members=members)

    base = os.path.abspath(outdir)
    out = []
    for root_dir, _dirs, files in os.walk(base):
        if os.path.abspath(root_dir) != base and not os.path.abspath(root_dir).startswith(base):
            continue
        for f in files:
            if f in SKIP_NAMES or f.startswith("._"):
                continue
            out.append(os.path.join(root_dir, f))
    out.sort(key=lambda p: p.lower())
    return out


def purge(root, days=7):
    """清理旧的解压缓存。"""
    try:
        now = time.time()
        for name in os.listdir(root):
            p = os.path.join(root, name)
            try:
                if os.path.isdir(p) and now - os.stat(p).st_mtime > days * 86400:
                    shutil.rmtree(p, ignore_errors=True)
            except Exception:
                continue
    except Exception:
        pass
