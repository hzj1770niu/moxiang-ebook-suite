# -*- coding: utf-8 -*-
"""生成「电子书阅读器」图标：墨色圆角底 + 打开的书 + 朱红书签。

用法：python make_icon.py  ->  输出 src/ebook_reader.ico 与 ebook_reader.png
多尺寸（16/24/32/48/64/128/256）全部由 1024 高分辨率线稿缩放出图，
保证任务栏、文件列表、大图标视图下都清晰。
"""
import os
from PIL import Image, ImageDraw, ImageFilter

S = 1024  # 主画布


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def rounded_mask(size, radius):
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def draw_icon():
    # 背景：左上深墨绿 -> 右下近黑，模拟「墨」
    bg = Image.new("RGB", (S, S), (0, 0, 0))
    d = ImageDraw.Draw(bg)
    c1, c2 = (44, 62, 58), (22, 26, 30)
    for y in range(S):
        d.line([(0, y), (S, y)], fill=lerp(c1, c2, y / (S - 1)))
    # 加一点左上高光，避免扁平
    glow = Image.new("L", (S, S), 0)
    ImageDraw.Draw(glow).ellipse([-S * 0.25, -S * 0.35, S * 0.85, S * 0.55], fill=70)
    glow = glow.filter(ImageFilter.GaussianBlur(S * 0.12))
    bg = Image.composite(Image.new("RGB", (S, S), (86, 108, 100)), bg, glow)

    bg = bg.convert("RGBA")
    bg.putalpha(rounded_mask(S, int(S * 0.20)))

    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    cx = S / 2
    top, bottom = S * 0.30, S * 0.76
    half = S * 0.255           # 半本书宽
    spine = S * 0.016          # 书脊宽度

    # 书影
    d.rounded_rectangle([cx - half, top + S * 0.02, cx + half, bottom + S * 0.02],
                        radius=int(S * 0.03), fill=(0, 0, 0, 90))

    # 左右两页：外侧略高、内侧（书脊）略低，形成翻开的 V 形
    lift = S * 0.026
    for sign in (-1, 1):
        x_out = cx + sign * half
        x_in = cx + sign * spine / 2
        pts = [(x_out, top + lift), (x_in, top), (x_in, bottom), (x_out, bottom - lift)]
        d.polygon(pts, fill=(250, 248, 242, 255))
        # 页面内侧的柔和阴影
        d.line([(x_in, top), (x_in, bottom)], fill=(206, 200, 186, 255), width=int(S * 0.008))

    # 书脊
    d.rectangle([cx - spine / 2, top, cx + spine / 2, bottom], fill=(232, 226, 212, 255))

    # 文字行：模拟正在阅读的一页（只画右页，左页留白更像摊开的书）
    line_c = (128, 132, 130, 255)
    for i in range(5):
        y = top + S * 0.085 + i * S * 0.062
        x0 = cx + spine / 2 + S * 0.035
        x1 = cx + half - S * 0.045 - (S * 0.06 if i == 4 else 0)
        d.rounded_rectangle([x0, y, x1, y + S * 0.018],
                            radius=int(S * 0.009), fill=line_c)
    # 左页也来两行，避免太空
    for i in range(2):
        y = top + S * 0.085 + i * S * 0.062
        x0 = cx - half + S * 0.045
        x1 = cx - spine / 2 - S * 0.035
        d.rounded_rectangle([x0, y, x1, y + S * 0.018],
                            radius=int(S * 0.009), fill=line_c)

    # 朱红书签：从书页顶部垂下
    bw = S * 0.052
    bx = cx + half * 0.42
    by0, by1 = top + lift - S * 0.012, top + S * 0.30
    d.polygon([(bx - bw, by0), (bx + bw, by0), (bx + bw, by1),
               (bx, by1 - S * 0.042), (bx - bw, by1)],
              fill=(198, 58, 48, 255))

    layer = Image.composite(layer, Image.new("RGBA", (S, S), (0, 0, 0, 0)),
                            layer.split()[3])
    out = Image.alpha_composite(bg, layer)
    return out


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    icon = draw_icon()
    png = os.path.join(here, "ebook_reader.png")
    icon.save(png)
    ico = os.path.join(here, "ebook_reader.ico")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    icon.resize((256, 256), Image.LANCZOS).save(ico, format="ICO", sizes=sizes)
    print("saved", png)
    print("saved", ico, os.path.getsize(ico), "bytes")


if __name__ == "__main__":
    main()
