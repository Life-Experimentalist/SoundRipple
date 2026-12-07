"""Draws site/og.png (1200x630, the card shown when the page is shared).

Run:  python tools/site_og.py
It reuses the rings and the fonts of the page and needs Microsoft Edge, which
draws the picture. Run it again after the rings or the headline change.
"""
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
OUT = SITE / "og.png"

PAGE = """<!doctype html><meta charset="utf-8"><style>
@font-face{font-family:Bricolage;src:url("%(bricolage)s");font-weight:200 800}
@font-face{font-family:Newsreader;src:url("%(newsreader)s");font-weight:200 800}
html,body{margin:0;width:1200px;height:630px;overflow:hidden;background:#E4EFEF}
.field{position:absolute;right:-250px;top:-185px;width:1000px;height:1000px;color:#0F172A}
.ring{fill:none;stroke:currentColor;stroke-width:1.6;opacity:var(--o)}
.source{fill:#086B65}
.copy{position:absolute;left:72px;top:0;bottom:0;width:640px;display:flex;flex-direction:column;justify-content:center}
.brand{display:flex;align-items:center;gap:16px;font:700 34px Bricolage,sans-serif;letter-spacing:-.02em;color:#0F172A;margin-bottom:44px}
.brand img{width:56px;height:56px}
h1{margin:0 0 26px;font:760 76px/.98 Bricolage,sans-serif;letter-spacing:-.045em;color:#0F172A}
p{margin:0;font:400 29px/1.4 Newsreader,serif;color:#3A4A5E}
</style>
<svg class="field" viewBox="0 0 1000 1000">%(rings)s<circle class="source" cx="500" cy="500" r="11"/></svg>
<div class="copy">
<div class="brand"><img src="%(logo)s" alt="">SoundRipple</div>
<h1>Android and Windows sound on your HomePod.</h1>
<p>Free and open source. Early software.</p>
</div>"""


def find_edge():
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        path = Path(os.environ.get(variable, "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if path.is_file():
            return str(path)
    raise SystemExit("Microsoft Edge was not found")


def main():
    html = (SITE / "index.html").read_text(encoding="utf-8")
    rings = re.search(r"<!--rings:start-->(.*?)<!--rings:end-->", html, re.S)[1]
    page = PAGE % {
        "bricolage": (SITE / "fonts" / "bricolage.woff2").as_uri(),
        "newsreader": (SITE / "fonts" / "newsreader.woff2").as_uri(),
        "logo": (SITE / "logo.svg").as_uri(),
        "rings": rings,
    }
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        source = Path(folder) / "og.html"
        source.write_text(page, encoding="utf-8")
        subprocess.run(
            [find_edge(), "--headless=new", "--disable-gpu", "--no-first-run",
             "--edge-skip-compat-layer-relaunch", "--hide-scrollbars",
             "--allow-file-access-from-files",
             f"--user-data-dir={Path(folder) / 'profile'}", "--virtual-time-budget=4000",
             "--window-size=1200,630", f"--screenshot={OUT}", source.as_uri()],
            capture_output=True, timeout=90, check=True)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
