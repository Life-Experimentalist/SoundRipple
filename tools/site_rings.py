"""Draws the ripple rings for site/index.html and writes them between the
<!--rings:start--> and <!--rings:end--> markers.

Run:  python tools/site_rings.py
The rings are slightly uneven closed curves around one point (500, 500), so
they read as water rather than as compass circles. The output is the same
every time (fixed seed), so a rerun changes nothing unless this file changes.
"""
import math
import random
import re
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "site" / "index.html"
RINGS = 15
POINTS = 16


def ring(index, rng):
    radius = 34 + index * 31 + index * index * 0.55
    wobble = 0.006 + 0.0018 * index
    k = rng.choice((2, 3, 4, 5))
    phase = rng.uniform(0, math.tau)
    pts = []
    for n in range(POINTS):
        a = math.tau * n / POINTS
        r = radius * (1 + wobble * math.sin(k * a + phase) + wobble * 0.5 * math.sin((k + 2) * a - phase))
        pts.append((500 + r * math.cos(a), 500 + r * math.sin(a)))
    # closed Catmull-Rom spline as cubic Beziers
    d = f"M{pts[0][0]:.0f} {pts[0][1]:.0f}"
    for n in range(POINTS):
        p0, p1, p2, p3 = (pts[(n + o) % POINTS] for o in (-1, 0, 1, 2))
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d += f"C{c1[0]:.0f} {c1[1]:.0f} {c2[0]:.0f} {c2[1]:.0f} {p2[0]:.0f} {p2[1]:.0f}"
    return d + "Z"


def main():
    rng = random.Random(7)
    lines = []
    for i in range(RINGS):
        opacity = max(0.16, 0.9 - i * 0.052)
        lines.append(f'<path class="ring" style="--i:{i};--o:{opacity:.2f}" d="{ring(i, rng)}"/>')
    block = "<!--rings:start-->\n" + "\n".join(lines) + "\n<!--rings:end-->"
    text = PAGE.read_text(encoding="utf-8")
    new = re.sub(r"<!--rings:start-->.*?<!--rings:end-->", lambda m: block, text, flags=re.S)
    if new == text and "<!--rings:start-->" not in text:
        raise SystemExit("markers not found in site/index.html")
    PAGE.write_text(new, encoding="utf-8")
    print(f"{RINGS} rings, {len(block)} bytes")


if __name__ == "__main__":
    main()
