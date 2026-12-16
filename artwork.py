"""Small scalable illustrations used by the dashboard, drawn entirely offline."""

import math

from PIL import Image, ImageDraw


def banner(width, height, dark):
    # Composite the thin route lines at twice their display resolution.
    w, h = max(1, width) * 2, max(1, height) * 2
    image = Image.new("RGB", (w, 1))
    left, right = (
        ((15, 44, 99), (22, 91, 188)) if dark else ((15, 56, 153), (29, 133, 239))
    )
    image.putdata(
        [
            tuple(round(a + (b - a) * i / w) for a, b in zip(left, right))
            for i in range(w)
        ]
    )
    image = image.resize((w, h))
    d = ImageDraw.Draw(image, "RGBA")
    for n in range(12):
        y = h * (1.08 + n * 0.038)
        points = [
            (
                x,
                y
                - h * 0.42 * math.sin((x / w - 0.4) * 5 + n * 0.014)
                - (x / w) ** 5 * h * 0.85,
            )
            for x in range(0, w + 6, 6)
        ]
        d.line(points, fill=(192, 229, 255, 36), width=2)
    x, y = w - h * 1.02, h * 0.47
    for r in (0.52, 0.76, 1.04):
        radius = r * h
        d.ellipse(
            (x - radius, y - radius, x + radius, y + radius),
            outline=(191, 226, 255, 45),
            width=2,
        )
    for i in range(28):
        xx = x - h * (0.1 + i * 0.088)
        yy = y + h * (0.10 + 0.22 * math.sin(i * 0.19) + i * 0.012)
        d.ellipse((xx - 2, yy - 2, xx + 2, yy + 2), fill=(206, 244, 255, 180))
    for dx, dy in ((0.52, 0.14), (-0.46, -0.24), (-1.12, -0.14), (0.17, 0.33)):
        xx, yy = x + dx * h, y + dy * h
        d.ellipse((xx - 5, yy - 5, xx + 5, yy + 5), fill=(174, 221, 255, 240))

    def poly(vertices, color):
        d.polygon([(x + dx * h, y + dy * h) for dx, dy in vertices], fill=color)

    tip = (0.36, -0.29)
    poly([(-0.41, 0.007), tip, (-0.13, 0.10)], "#ffffff")
    poly([(-0.13, 0.10), tip, (-0.11, 0.33)], "#73bcff")
    poly([(-0.11, 0.33), (-0.04, 0.155), (0.045, 0.177)], "#4087e9")
    poly([(-0.04, 0.155), tip, (0.15, 0.32)], "#d2f1ff")
    mask = Image.new("L", (w, h))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=24, fill=255)
    image.putalpha(mask)
    return image.resize((width, height), Image.Resampling.LANCZOS)


def gauge(size, used, dark):
    side = size * 4
    im = Image.new("RGBA", (side, side))
    pen = ImageDraw.Draw(im)
    thickness = round(side * 0.092)
    box = (3, 3, side - 4, side - 4)
    pen.ellipse(box, outline="#304463" if dark else "#e5effe", width=thickness)
    if used is not None and used > 0:
        color = (
            ("#61bcff" if dark else "#2764ee")
            if used < 90
            else ("#ffb358" if dark else "#df7713")
        )
        pen.arc(box, start=-90, end=-90 + 3.6 * used, fill=color, width=thickness)
        r = (side - thickness) / 2 - 3
        for a in (0, math.tau * used / 100):
            x, y = side / 2 + math.sin(a) * r, side / 2 - math.cos(a) * r
            t = thickness / 2
            pen.ellipse((x - t, y - t, x + t, y + t), fill=color)
    return im.resize((size, size), Image.Resampling.LANCZOS)


def metric_icon(index, dark):
    image = Image.new("RGBA", (96, 96))
    pen = ImageDraw.Draw(image)
    ink = "#8ac5ff" if dark else "#245fe2"
    pen.rounded_rectangle((0, 0, 95, 95), 26, fill="#203e64" if dark else "#edf4ff")
    if index == 0:
        pen.rounded_rectangle((22, 24, 74, 62), 9, outline=ink, width=5)
        pen.line((48, 62, 48, 72), fill=ink, width=5)
        pen.line((34, 72, 62, 72), fill=ink, width=5)
    elif index == 1:
        pen.line(
            [(17, 49), (32, 49), (41, 25), (55, 70), (64, 46), (79, 46)],
            fill=ink,
            width=6,
            joint="curve",
        )
    else:
        pen.ellipse((21, 21, 75, 75), outline=ink, width=5)
        if index == 2:
            pen.line([(34, 48), (45, 59), (64, 38)], fill=ink, width=6, joint="curve")
        elif index == 3:
            pen.line([(48, 30), (48, 49), (61, 56)], fill=ink, width=5, joint="curve")
        else:
            for x in (35, 48, 61):
                pen.ellipse((x - 3, 45, x + 3, 51), fill=ink)
    return image.resize((34, 34), Image.Resampling.LANCZOS)
