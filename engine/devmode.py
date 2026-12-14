# -*- coding: utf-8 -*-
"""打印机 DEVMODE 构造与能力查询。

核心思路：拿到打印机的默认 DEVMODE（PyDEVMODE 带完整私有驱动数据），
只修改我们要控制的字段并设置 dmFields 位，然后交给 CreateDC，
这样 GDI 打印时驱动就会按这些设置工作（份数、双面、彩色等都由驱动执行）。
"""
import ctypes

import win32print
import win32con

_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
_gdi32.GetDeviceCaps.restype = ctypes.c_int
_gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
_gdi32.DeleteDC.restype = ctypes.c_int


def get_device_caps(hdc, index):
    """win32gui 没有 GetDeviceCaps，直接用 gdi32。hdc 可以是 int 或 PyHANDLE。"""
    try:
        handle = int(hdc)
    except Exception:
        handle = hdc
    return int(_gdi32.GetDeviceCaps(ctypes.c_void_p(handle), index))


def delete_dc(hdc):
    try:
        handle = int(hdc)
    except Exception:
        handle = hdc
    try:
        return bool(_gdi32.DeleteDC(ctypes.c_void_p(handle)))
    except Exception:
        return False

HORZRES = 8
VERTRES = 10
LOGPIXELSX = 88
LOGPIXELSY = 90
PHYSICALWIDTH = 110
PHYSICALHEIGHT = 111
PHYSICALOFFSETX = 112
PHYSICALOFFSETY = 113

DC_COPIES = 18
DC_DUPLEX = 7
DC_COLORDEVICE = 32
DC_ORIENTATION = 34
DC_PAPERNAMES = 16
DC_PAPERS = 2
DC_PAPERSIZE = 3

# dmFields 位（部分常量 win32con 未提供时用字面量）
DM_ORIENTATION = 0x00000001
DM_PAPERSIZE = 0x00000002
DM_PAPERLENGTH = 0x00000004
DM_PAPERWIDTH = 0x00000008
DM_COPIES = 0x00000100
DM_DUPLEX = 0x00001000
DM_COLOR = 0x00000800
DM_PRINTQUALITY = 0x00000400
DM_MEDIATYPE = 0x00020000

DMPAPER_USER = 256

DMORIENT_PORTRAIT = 1
DMORIENT_LANDSCAPE = 2

DMDUP_SIMPLEX = 1
DMDUP_VERTICAL = 2      # 长边翻转（像书本）
DMDUP_HORIZONTAL = 3    # 短边翻转（像台历）

DMCOLOR_MONOCHROME = 1
DMCOLOR_COLOR = 2

# 纸张名 -> DMPAPER 常量
PAPERS = [
    ("A4", win32con.DMPAPER_A4),
    ("A3", win32con.DMPAPER_A3),
    ("A5", win32con.DMPAPER_A5),
    ("B4", win32con.DMPAPER_B4),
    ("B5", win32con.DMPAPER_B5),
    ("Letter", win32con.DMPAPER_LETTER),
    ("Legal", win32con.DMPAPER_LEGAL),
    ("Folio(16K)", win32con.DMPAPER_FOLIO),
    ("Tabloid(11x17)", win32con.DMPAPER_TABLOID),
]
PAPER_MAP = dict(PAPERS)
PAPER_LABELS = [n for n, _ in PAPERS]


_CAPS_CACHE = {}
_INFO_CACHE = {}


def printer_info(name):
    """缓存 driver / port / 状态，避免反复 OpenPrinter 拖慢页面加载。"""
    if name in _INFO_CACHE:
        return _INFO_CACHE[name]
    info = {"name": name, "driver": "", "port": "", "status": 0, "error": ""}
    try:
        h = win32print.OpenPrinter(name)
        try:
            p = win32print.GetPrinter(h, 2)
            info["driver"] = p.get("pDriverName", "")
            info["port"] = p.get("pPortName", "")
            info["status"] = p.get("Status", 0)
        finally:
            win32print.ClosePrinter(h)
    except Exception as exc:
        info["error"] = str(exc)
    _INFO_CACHE[name] = info
    return info


def list_printers():
    """枚举本机打印机，附带基本信息与默认标记。"""
    try:
        default = win32print.GetDefaultPrinter()
    except Exception:
        default = ""
    out = []
    try:
        items = win32print.EnumPrinters(2 | 4)  # LOCAL | CONNECTIONS
    except Exception:
        items = win32print.EnumPrinters(2)
    seen = set()
    for flags, desc, name, comment in items:
        if name in seen:
            continue
        seen.add(name)
        info = printer_info(name)
        item = {"name": name, "isDefault": name == default, "driver": info["driver"],
                "port": info["port"], "comment": comment or "",
                "offline": bool(info["status"] & 0x00000080) or bool(info["status"] & 0x00001000)}
        if info["error"]:
            item["error"] = info["error"]
        out.append(item)
    out.sort(key=lambda x: (not x["isDefault"], x["name"]))
    return out


def printer_caps(name):
    """查询打印机能力（会缓存）。返回 None 表示未知。"""
    if name in _CAPS_CACHE:
        return dict(_CAPS_CACHE[name])
    caps = {"duplex": None, "color": None, "copies": None, "defaultColor": None, "defaultDuplex": None}
    try:
        info = printer_info(name)
        port = info["port"]
        dm = None
        try:
            h = win32print.OpenPrinter(name)
            try:
                dm = win32print.GetPrinter(h, 2).get("pDevMode")
            finally:
                win32print.ClosePrinter(h)
        except Exception:
            dm = None

        if dm is not None:
            try:
                caps["defaultColor"] = int(dm.Color)
            except Exception:
                pass
            try:
                caps["defaultDuplex"] = int(dm.Duplex)
            except Exception:
                pass

        def q(cap):
            try:
                return win32print.DeviceCapabilities(name, port, cap, dm)
            except Exception:
                return None

        caps["duplex"] = q(DC_DUPLEX)      # 1=仅单面 2=单面+长边 3=+短边
        caps["color"] = q(DC_COLORDEVICE)  # 1=仅单色 2=支持彩色
        caps["copies"] = q(DC_COPIES)
    except Exception:
        pass
    _CAPS_CACHE[name] = caps
    return dict(caps)


_PAPER_CACHE = {}


def _size_mm(x, y):
    """DC_PAPERSIZE 单位是 0.1mm，转成 mm。"""
    try:
        return round(float(x) / 10.0, 1), round(float(y) / 10.0, 1)
    except Exception:
        return 0.0, 0.0


def printer_papers(name):
    """枚举打印机驱动支持的纸张（含"发票new"这类自定义表单）。

    返回 [{"name","id","w","h","builtin"}]，w/h 单位 mm；id 可直接作为 DMDEVMODE.dmPaperSize。
    """
    if name in _PAPER_CACHE:
        return [dict(p) for p in _PAPER_CACHE[name]]
    out = []
    try:
        port = printer_info(name)["port"]

        names = win32print.DeviceCapabilities(name, port, DC_PAPERNAMES, None) or []
        ids = win32print.DeviceCapabilities(name, port, DC_PAPERS, None) or []
        sizes = win32print.DeviceCapabilities(name, port, DC_PAPERSIZE, None) or []
        for i, raw_name in enumerate(names):
            label = (raw_name or "").strip()
            if not label:
                continue
            pid = ids[i] if i < len(ids) else 0
            try:
                pid = int(pid)
            except Exception:
                pid = 0
            w = h = 0.0
            if i < len(sizes):
                sz = sizes[i]
                try:
                    x, y = (sz.get("x"), sz.get("y")) if isinstance(sz, dict) else (sz[0], sz[1])
                    w, h = _size_mm(x, y)
                except Exception:
                    pass
            out.append({"name": label, "id": pid, "w": w, "h": h,
                        "builtin": pid != DMPAPER_USER})
    except Exception:
        out = []
    if not out:
        out = [{"name": n, "id": pid, "w": 0.0, "h": 0.0, "builtin": True} for n, pid in PAPERS]
    _PAPER_CACHE[name] = out
    return [dict(p) for p in out]


def resolve_paper(name, papers):
    """按名称/id 在驱动纸张表里找一项，尽量模糊匹配。"""
    want = (name or "").strip()
    if not want or not papers:
        return None
    for p in papers:
        if p["name"] == want:
            return p
    low = want.lower().replace(" ", "")
    for p in papers:
        if p["name"].lower().replace(" ", "") == low:
            return p
    for p in papers:
        pn = p["name"].lower().replace(" ", "")
        if low and (low in pn or pn in low):
            return p
    return None


def build_devmode(printer, preset):
    """在打印机默认 DEVMODE 基础上套用预设，返回 PyDEVMODE（失败返回 None）。"""
    dm = None
    h = win32print.OpenPrinter(printer)
    try:
        info = win32print.GetPrinter(h, 2)
        dm = info.get("pDevMode")
    finally:
        win32print.ClosePrinter(h)
    if dm is None:
        return None

    fields = int(dm.Fields)

    paper = (preset.get("paper") or "").strip()
    papers = printer_papers(printer)
    chosen = None
    pid = preset.get("paperId")
    if pid:
        for p in papers:
            if p["id"] == pid:
                chosen = p
                break
    if chosen is None and paper:
        chosen = resolve_paper(paper, papers)
    if chosen is not None:
        try:
            dm.PaperSize = int(chosen["id"])
            fields |= DM_PAPERSIZE
            # 驱动自报的自定义表单（dmPaperSize=256）需要显式给宽高
            if int(chosen["id"]) == DMPAPER_USER and chosen["w"] > 0 and chosen["h"] > 0:
                dm.PaperWidth = int(round(chosen["w"] * 10))
                dm.PaperLength = int(round(chosen["h"] * 10))
                fields |= DM_PAPERWIDTH | DM_PAPERLENGTH
        except Exception:
            pass
    elif paper in PAPER_MAP:
        try:
            dm.PaperSize = PAPER_MAP[paper]
            fields |= DM_PAPERSIZE
        except Exception:
            pass

    orient = DMORIENT_LANDSCAPE if preset.get("orientation") == "landscape" else DMORIENT_PORTRAIT
    try:
        dm.Orientation = orient
        fields |= DM_ORIENTATION
    except Exception:
        pass

    duplex = {"simplex": DMDUP_SIMPLEX,
              "long": DMDUP_VERTICAL,
              "short": DMDUP_HORIZONTAL}.get(preset.get("duplex", "simplex"), DMDUP_SIMPLEX)
    try:
        dm.Duplex = duplex
        fields |= DM_DUPLEX
    except Exception:
        pass

    color = DMCOLOR_COLOR if preset.get("color") == "color" else DMCOLOR_MONOCHROME
    try:
        dm.Color = color
        fields |= DM_COLOR
    except Exception:
        pass

    try:
        copies = max(1, min(999, int(preset.get("copies") or 1)))
    except Exception:
        copies = 1
    try:
        dm.Copies = copies
        fields |= DM_COPIES
    except Exception:
        pass

    try:
        dm.Fields = fields
    except Exception:
        pass
    return dm


def describe(printer, preset):
    """生成人类可读的 DEVMODE 结果，用于预览/诊断（不发送打印作业）。"""
    import win32gui
    result = {"ok": False, "printer": printer}
    hdc = None
    try:
        dm = build_devmode(printer, preset)
        if dm is None:
            result["error"] = "无法读取打印机 DEVMODE"
            return result
        hdc = win32gui.CreateDC("WINSPOOL", printer, dm)
        result["deviceCaps"] = {
            "dpiX": get_device_caps(hdc, LOGPIXELSX),
            "dpiY": get_device_caps(hdc, LOGPIXELSY),
            "printW": get_device_caps(hdc, HORZRES),
            "printH": get_device_caps(hdc, VERTRES),
            "physW": get_device_caps(hdc, PHYSICALWIDTH),
            "physH": get_device_caps(hdc, PHYSICALHEIGHT),
            "offX": get_device_caps(hdc, PHYSICALOFFSETX),
            "offY": get_device_caps(hdc, PHYSICALOFFSETY),
        }
        d = result["deviceCaps"]
        dpi = d["dpiX"] or 300
        result["paperMM"] = [round(d["physW"] / dpi * 25.4, 1), round(d["physH"] / dpi * 25.4, 1)]
        result["orientationSeen"] = "landscape" if d["physW"] > d["physH"] else "portrait"
        result["ok"] = True
    except Exception as exc:
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        if hdc:
            delete_dc(hdc)
    return result
