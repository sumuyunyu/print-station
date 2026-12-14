# -*- coding: utf-8 -*-
"""生成 exe 图标：蓝底圆角 + 白色打印机图形，输出 app.ico。"""
import os

from PIL import Image, ImageDraw

SIZE = 256
BG = (37, 99, 235)
WHITE = (255, 255, 255)
SHADE = (219, 234, 254)


def rounded(size, radius, fill):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=fill)
    return img


def draw_printer(size):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = size / 256.0
    # 纸张（上方露出）
    d.rounded_rectangle([80 * u, 40 * u, 176 * u, 114 * u], radius=8 * u, fill=WHITE)
    # 机身
    d.rounded_rectangle([44 * u, 100 * u, 212 * u, 184 * u], radius=16 * u, fill=WHITE)
    # 出纸托盘（与机身之间留一道底色缝，避免糊成一团）
    d.rounded_rectangle([68 * u, 190 * u, 188 * u, 218 * u], radius=9 * u, fill=WHITE)
    # 机身细节：出纸口
    d.rounded_rectangle([90 * u, 126 * u, 166 * u, 140 * u], radius=7 * u, fill=BG)
    # 指示灯
    d.ellipse([178 * u, 118 * u, 194 * u, 134 * u], fill=(96, 165, 250))
    # 纸上三条内容线
    for i, y in enumerate((62, 78, 94)):
        w = 68 if i < 2 else 40
        d.rounded_rectangle([94 * u, y * u, (94 + w) * u, (y + 7) * u], radius=4 * u, fill=SHADE)
    return img


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(os.path.dirname(here), "app.ico")
    base = rounded(SIZE, 52, BG)
    base.alpha_composite(draw_printer(SIZE))
    base.save(out, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print("icon ->", out)


if __name__ == "__main__":
    main()
