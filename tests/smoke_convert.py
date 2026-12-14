# -*- coding: utf-8 -*-
"""端到端 dry-run 测试：生成样例文件 → 转 PDF → 渲染 → 出预览图，全程不发打印作业。"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.stdout.reconfigure(encoding="utf-8")

from engine import convert, devmode, printing  # noqa: E402

OUT = os.path.join(BASE, ".cache", "test")
os.makedirs(OUT, exist_ok=True)


def make_docx(path):
    import docx
    d = docx.Document()
    d.add_heading("批量打印工作台 · 测试文档", 0)
    for i in range(1, 4):
        d.add_heading("第 %d 节 章节标题" % i, level=1)
        d.add_paragraph("这是一段用于验证光栅打印效果的正文。中英文混排 Mixed ASCII 12345 —— "
                        "检查字距、行距与页边距是否与原文一致。")
        t = d.add_table(rows=3, cols=3)
        for r in range(3):
            for c in range(3):
                t.cell(r, c).text = "R%dC%d" % (r + 1, c + 1)
        d.add_page_break()
    d.save(path)
    return path


def make_png(path):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1200, 800), (255, 255, 255))
    dr = ImageDraw.Draw(img)
    dr.rectangle([20, 20, 1180, 780], outline=(0, 90, 180), width=6)
    dr.text((60, 90), "TEST IMAGE / 图片打印验证", fill=(0, 0, 0))
    img.save(path)
    return path


docx_path = make_docx(os.path.join(OUT, "sample.docx"))
png_path = make_png(os.path.join(OUT, "sample.png"))
print("样例:", docx_path, "|", png_path)

cache = convert.PdfCache(os.path.join(BASE, ".cache", "pdf"))

for src in (docx_path, png_path):
    print("\n=== %s (%s) ===" % (os.path.basename(src), convert.kind_of(src)))
    try:
        pages = convert.count_pages(src, cache)
        print("  页数:", pages)
        factory = convert.make_page_factory(src, cache, dpi=convert.QUALITY_DPI["high"], on_log=print)
        imgs = []
        for img, label in factory():
            imgs.append(img)
            print("  ", label, img.size, img.mode)
        if not imgs:
            print("  !! 无页面产出")
            continue
        preset = {"paper": "A4", "orientation": "portrait", "duplex": "simplex",
                  "color": "mono", "copies": 1, "fit": "fit"}
        printer = devmode.list_printers()[0]["name"]
        jpg, caps = printing.preview_page(printer, preset, imgs[0])
        out_jpg = os.path.join(OUT, os.path.splitext(os.path.basename(src))[0] + "_preview.jpg")
        with open(out_jpg, "wb") as f:
            f.write(jpg)
        print("  预览图:", out_jpg, "(%d KB)" % (len(jpg) // 1024), "caps:", caps.get("physW"), "x", caps.get("physH"))
    except Exception as exc:
        import traceback
        traceback.print_exc()

try:
    cache.converter.quit_all()
except Exception:
    pass
print("\n完成")
