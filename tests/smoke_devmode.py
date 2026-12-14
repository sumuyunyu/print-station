# -*- coding: utf-8 -*-
"""打印引擎冒烟测试：只验证 DEVMODE 是否真正生效，不发送任何打印作业。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from engine import devmode, printing  # noqa: E402

PRINTER = sys.argv[1] if len(sys.argv) > 1 else devmode.list_printers()[0]["name"]

print("打印机:", PRINTER)
for p in devmode.list_printers():
    print("  -", p["name"], "| 默认" if p["isDefault"] else "", "| offline" if p["offline"] else "")
print("能力:", devmode.printer_caps(PRINTER))

cases = [
    ("A4 纵向 单面 黑白 1份", {"paper": "A4", "orientation": "portrait", "duplex": "simplex", "color": "mono", "copies": 1}),
    ("A4 横向 单面 黑白 1份", {"paper": "A4", "orientation": "landscape", "duplex": "simplex", "color": "mono", "copies": 1}),
    ("A3 横向 双面长边 彩色 2份", {"paper": "A3", "orientation": "landscape", "duplex": "long", "color": "color", "copies": 2}),
]
for label, preset in cases:
    r = devmode.describe(PRINTER, preset)
    print("\n[%s]" % label)
    if not r["ok"]:
        print("  失败:", r.get("error"))
        continue
    d = r["deviceCaps"]
    print("  dpi=%sx%s 可打印=%sx%s 物理=%sx%s 偏移=%s,%s" % (
        d["dpiX"], d["dpiY"], d["printW"], d["printH"], d["physW"], d["physH"], d["offX"], d["offY"]))
    print("  纸张尺寸(mm):", r["paperMM"], "识别方向:", r["orientationSeen"])

print("\n--- 会话级验证（CreateDC，不发作业）---")
preset = {"paper": "A4", "orientation": "portrait", "duplex": "simplex", "color": "mono", "copies": 3, "fit": "fit"}
with printing.PrintSession(PRINTER, preset, dry_run=True) as s:
    print("  可打印区:", s.page_pixels(), "device_copies=", s.device_copies, "loop=", s.loop_count)
