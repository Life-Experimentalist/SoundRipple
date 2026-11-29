#!/usr/bin/env python3
"""Draws the device icons in the speaker pickers, once, for both apps.

Writes windows/ui/devices/NAME.svg and android/.../drawable/ic_device_NAME.xml from the
same shapes, so the two never drift apart. The drawings are our own: plain shapes lit
from the top left, with gradients for depth, and no maker's artwork or logo.

    python tools/device_icons.py

Only what an Android vector drawable can also do is used: paths, linear and circular
gradients, and a translated and scaled group (that is how an oval soft shadow is made).
"""

import math
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SVG_DIR = REPO / "windows/ui/devices"
ANDROID_DIR = REPO / "android/app/src/main/res/drawable"
SIZE = 64


def number(value):
    return f"{round(value, 3):g}"


def linear(x1, y1, x2, y2, *stops):
    return ("linear", (x1, y1, x2, y2), stops)


def radial(cx, cy, r, *stops):
    return ("radial", (cx, cy, r), stops)


def shape(d, fill=None, stroke=None, width=0, group=None):
    """fill and stroke are (color, alpha), or fill is a gradient made above."""
    return {"d": d, "fill": fill, "stroke": stroke, "width": width, "group": group}


def ellipse(cx, cy, rx, ry):
    left, right, y, a, b = (number(v) for v in (cx - rx, cx + rx, cy, rx, ry))
    return f"M{left} {y}A{a} {b} 0 1 0 {right} {y}A{a} {b} 0 1 0 {left} {y}Z"


def soft_oval(cx, cy, r, squash, color, alpha):
    """An oval that fades to nothing at its edge: a soft shadow or a glow."""
    fill = radial(0, 0, r, (0, color, alpha), (0.55, color, alpha * 0.6), (1, color, 0))
    return shape(ellipse(0, 0, r, r), fill, group=(cx, cy, 1, squash))


def shadow(cx, cy, r):
    return soft_oval(cx, cy, r, 0.18, "#020617", 0.45)


def round_body(outline, light_x, light_y):
    """The fabric-covered body shared by the two round speakers."""
    return [
        shape(outline, radial(light_x, light_y, 40, (0, "#B6C2D4", 1), (0.42, "#5B677D", 1), (1, "#1A2233", 1))),
        shape(outline, stroke=("#CBD5E1", 0.35), width=0.8),
    ]


def top_light(cy, rx, ry):
    """The dark top plate with a glow in the app's teal."""
    return [
        shape(ellipse(32, cy, rx, ry), linear(32, cy - ry, 32, cy + ry, (0, "#0B1220", 1), (1, "#334155", 1))),
        soft_oval(32, cy, rx * 0.78, ry / rx, "#5EEAD4", 1),
        shape(ellipse(32, cy, rx, ry), stroke=("#E2E8F0", 0.45), width=0.7),
    ]


def mesh(cy, rx, ry, first, last, rows, sag):
    """A dot grid that wraps around a round body: dots crowd and narrow toward the sides."""
    dots = []
    for row in range(rows):
        base = first + (last - first) * row / (rows - 1)
        for column in range(-4, 5):
            angle = math.radians((column + (row % 2) / 2) * 17)
            if abs(angle) > math.radians(70):
                continue
            y = base + sag * math.cos(angle)
            half = rx * math.sqrt(max(0.0, 1 - ((y - cy) / ry) ** 2))
            x = 32 + half * 0.94 * math.sin(angle)
            wide = 0.25 + 0.6 * math.cos(angle)
            dots.append(ellipse(round(x, 2), round(y, 2), round(wide, 2), 0.75))
    return shape("".join(dots), ("#E2E8F0", 0.24))


HOMEPOD = [
    shadow(32, 57, 23),
    *round_body("M18 14C22 8.5 42 8.5 46 14C50.5 19 52 26 52 34C52 43 50 50 46 53C40 58 24 58 18 53"
                "C14 50 12 43 12 34C12 26 13.5 19 18 14Z", 24, 22),
    mesh(33, 20, 24, 21.5, 47.5, 9, 4.5),
    *top_light(15, 13.5, 4.4),
]

HOMEPOD_MINI = [
    shadow(32, 56, 23),
    *round_body("M19 22C23 18 41 18 45 22C50.5 25.5 53 31 53 37.5C53 48 43.5 55.5 32 55.5"
                "C20.5 55.5 11 48 11 37.5C11 31 13.5 25.5 19 22Z", 23, 29),
    mesh(37, 21, 19.5, 28.5, 47.5, 7, 4.5),
    *top_light(22, 13, 4.2),
]

_TV_TOP = ("M28.4 18.2C30.6 17.1 33.4 17.1 35.6 18.2L54.6 27.7C56.8 28.8 56.8 30.2 54.6 31.3L35.6 40.8"
           "C33.4 41.9 30.6 41.9 28.4 40.8L9.4 31.3C7.2 30.2 7.2 28.8 9.4 27.7Z")
_TV_SIDES = ("M7.7 29.5L7.7 39.5C7.7 40.6 8.3 41.3 9.4 41.9L28.4 51.4C30.6 52.5 33.4 52.5 35.6 51.4L54.6 41.9"
             "C55.7 41.3 56.3 40.6 56.3 39.5L56.3 29.5Z")

APPLE_TV = [
    shadow(32, 51, 28),
    shape(_TV_SIDES, linear(8, 40, 56, 40, (0, "#56637A", 1), (0.49, "#2F3A4E", 1), (0.51, "#121A2A", 1),
                            (1, "#222C3F", 1))),
    shape(_TV_SIDES, stroke=("#94A3B8", 0.4), width=0.7),
    shape(_TV_TOP, linear(18, 20, 44, 42, (0, "#8A96AA", 1), (0.5, "#475569", 1), (1, "#263144", 1))),
    shape(_TV_TOP, stroke=("#E2E8F0", 0.5), width=0.7),
    soft_oval(27, 26, 15, 0.45, "#E2E8F0", 0.28),
    soft_oval(45, 41.6, 4.5, 1, "#2DD4BF", 0.6),
    shape(ellipse(45, 41.6, 1.4, 1.4), ("#99F6E4", 1)),
]

_LID = "M17 11H47C48.7 11 50 12.3 50 14V42H14V14C14 12.3 15.3 11 17 11Z"
_BASE = "M11 42H53L60 49.5C60 51.4 58.8 52.5 57 52.5H7C5.2 52.5 4 51.4 4 49.5Z"

COMPUTER = [
    shadow(32, 54, 30),
    shape(_LID, linear(14, 11, 50, 42, (0, "#CBD5E1", 1), (0.35, "#64748B", 1), (1, "#334155", 1))),
    shape("M17 14H47V39H17Z", linear(17, 14, 47, 39, (0, "#0F172A", 1), (0.55, "#134E4A", 1), (1, "#2DD4BF", 1))),
    shape("M17 14H35L22 39H17Z", ("#FFFFFF", 0.09)),
    shape(_BASE, linear(32, 42, 32, 52, (0, "#94A3B8", 1), (0.7, "#E2E8F0", 1), (1, "#CBD5E1", 1))),
    shape("M4 49.5H60C60 51.4 58.8 52.5 57 52.5H7C5.2 52.5 4 51.4 4 49.5Z", ("#475569", 1)),
    shape("M26 42H38L37.2 44C37 44.5 36.6 44.8 36 44.8H28C27.4 44.8 27 44.5 26.8 44Z", ("#64748B", 1)),
]


def cone(cx, cy, r):
    return [
        shape(ellipse(cx, cy, r + 1.4, r + 1.4),
              linear(cx - r, cy - r, cx + r, cy + r, (0, "#0B1220", 1), (1, "#94A3B8", 1))),
        shape(ellipse(cx, cy, r, r), radial(cx + r * 0.25, cy + r * 0.3, r * 1.4,
                                            (0, "#475569", 1), (0.7, "#1E293B", 1), (1, "#0B1220", 1))),
        shape(ellipse(cx, cy, r * 0.38, r * 0.38), radial(cx - r * 0.14, cy - r * 0.16, r * 0.6,
                                                          (0, "#CCFBF1", 1), (0.45, "#2DD4BF", 1),
                                                          (1, "#0F766E", 1))),
    ]


SPEAKER = [
    shadow(34, 56, 25),
    shape("M42 14L51 9.5C52.2 9 53 9.7 53 11V48C53 49 52.6 49.7 51.7 50.2L42 56Z",
          linear(42, 30, 53, 30, (0, "#1E293B", 1), (1, "#0F172A", 1))),
    shape("M13.5 14.2L23 9.4C23.6 9.1 24.2 9 25 9H50.5L42 14Z",
          linear(20, 9, 42, 14, (0, "#A5B1C4", 1), (1, "#55627A", 1))),
    shape("M16 14H39C40.7 14 42 15.3 42 17V53C42 54.7 40.7 56 39 56H16C14.3 56 13 54.7 13 53V17"
          "C13 15.3 14.3 14 16 14Z",
          linear(13, 14, 42, 56, (0, "#7C899F", 1), (0.45, "#475569", 1), (1, "#263144", 1))),
    shape("M16 14.4H39C40.5 14.4 41.6 15.5 41.6 17", stroke=("#E2E8F0", 0.55), width=0.8),
    *cone(27.5, 23.5, 4.2),
    *cone(27.5, 42, 9),
]

ICONS = {"homepod": HOMEPOD, "homepod-mini": HOMEPOD_MINI, "appletv": APPLE_TV, "computer": COMPUTER,
         "speaker": SPEAKER}


def to_svg(name, shapes):
    defs, body = [], []
    for index, item in enumerate(shapes):
        attrs = [f'd="{item["d"]}"']
        fill = item["fill"]
        if fill is None:
            attrs.append('fill="none"')
        elif len(fill) == 2:
            attrs.append(f'fill="{fill[0]}"')
            if fill[1] != 1:
                attrs.append(f'fill-opacity="{number(fill[1])}"')
        else:
            kind, geometry, stops = fill
            gid = f"g{index}"
            names = ("x1", "y1", "x2", "y2") if kind == "linear" else ("cx", "cy", "r")
            where = " ".join(f'{key}="{number(value)}"' for key, value in zip(names, geometry))
            inner = "".join(
                f'<stop offset="{number(at)}" stop-color="{color}" stop-opacity="{number(alpha)}"/>'
                for at, color, alpha in stops)
            defs.append(f'<{kind}Gradient id="{gid}" gradientUnits="userSpaceOnUse" {where}>{inner}</{kind}Gradient>')
            attrs.append(f'fill="url(#{gid})"')
        if item["stroke"]:
            color, alpha = item["stroke"]
            attrs.append(f'stroke="{color}" stroke-opacity="{number(alpha)}" stroke-width="{number(item["width"])}" '
                         'stroke-linecap="round"')
        path = f"<path {' '.join(attrs)}/>"
        if item["group"]:
            tx, ty, sx, sy = item["group"]
            path = f'<g transform="translate({number(tx)} {number(ty)}) scale({number(sx)} {number(sy)})">{path}</g>'
        body.append("  " + path)
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE} {SIZE}">',
        f"  <!-- {name}: made by tools/device_icons.py, edit that file instead -->",
        "  <defs>", *("    " + d for d in defs), "  </defs>",
        *body, "</svg>", ""])


def argb(color, alpha):
    return f"#{round(alpha * 255):02X}{color[1:]}"


def to_android(name, shapes):
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           f"<!-- {name}: made by tools/device_icons.py, edit that file instead -->",
           '<vector xmlns:android="http://schemas.android.com/apk/res/android"',
           '    xmlns:aapt="http://schemas.android.com/aapt"',
           '    android:width="48dp"',
           '    android:height="48dp"',
           f'    android:viewportWidth="{SIZE}"',
           f'    android:viewportHeight="{SIZE}">']
    for item in shapes:
        pad = "    "
        if item["group"]:
            tx, ty, sx, sy = item["group"]
            out.append(f'{pad}<group android:translateX="{number(tx)}" android:translateY="{number(ty)}" '
                       f'android:scaleX="{number(sx)}" android:scaleY="{number(sy)}">')
            pad += "    "
        attrs = [f'android:pathData="{item["d"]}"']
        fill = item["fill"]
        gradient = fill is not None and len(fill) == 3
        if fill is not None and not gradient:
            attrs.append(f'android:fillColor="{argb(*fill)}"')
        if item["stroke"]:
            attrs += [f'android:strokeColor="{argb(*item["stroke"])}"',
                      f'android:strokeWidth="{number(item["width"])}"', 'android:strokeLineCap="round"']
        if not gradient:
            out.append(f"{pad}<path {' '.join(attrs)} />")
        else:
            kind, geometry, stops = fill
            names = (("startX", "startY", "endX", "endY") if kind == "linear"
                     else ("centerX", "centerY", "gradientRadius"))
            where = " ".join(f'android:{key}="{number(value)}"' for key, value in zip(names, geometry))
            out.append(f"{pad}<path {' '.join(attrs)}>")
            out.append(f'{pad}    <aapt:attr name="android:fillColor">')
            out.append(f'{pad}        <gradient android:type="{kind}" {where}>')
            out += [f'{pad}            <item android:offset="{number(at)}" android:color="{argb(color, alpha)}" />'
                    for at, color, alpha in stops]
            out += [f"{pad}        </gradient>", f"{pad}    </aapt:attr>", f"{pad}</path>"]
        if item["group"]:
            out.append("    </group>")
    out += ["</vector>", ""]
    return "\n".join(out)


def main():
    SVG_DIR.mkdir(parents=True, exist_ok=True)
    for name, shapes in ICONS.items():
        (SVG_DIR / f"{name}.svg").write_text(to_svg(name, shapes), encoding="utf-8", newline="\n")
        android = ANDROID_DIR / f"ic_device_{name.replace('-', '_')}.xml"
        android.write_text(to_android(name, shapes), encoding="utf-8", newline="\n")
        print(f"wrote {name}")


if __name__ == "__main__":
    main()
