"""Makes ui/icon.ico and ui/logo.svg from logo.svg at the repository root.

Run it again after the logo changes:  uv run python make_icon.py
It needs nothing but Microsoft Edge, which draws the SVG at each size.
"""
import base64
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
SOURCE = HERE.parent / "logo.svg"
BITMAP_SIZES = (16, 20, 24, 32, 40, 48, 64)  # plain bitmaps, which every Windows reader understands
PNG_SIZE = 256

PAGE = """<!doctype html><pre id="out"></pre><script>
const image = new Image();
image.onload = () => {
  const lines = [%s].map((size) => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    context.drawImage(image, 0, 0, size, size);
    if (size === %d) return size + " " + canvas.toDataURL("image/png").split(",")[1];
    let raw = "";
    context.getImageData(0, 0, size, size).data.forEach((b) => (raw += String.fromCharCode(b)));
    return size + " " + btoa(raw);
  });
  document.getElementById("out").textContent = "BEGIN\\n" + lines.join("\\n") + "\\nEND";
};
image.src = "data:image/svg+xml;base64,%s";
</script>"""


def find_edge():
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        path = Path(os.environ.get(variable, "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if path.is_file():
            return str(path)
    raise SystemExit("Microsoft Edge was not found")


def draw(svg):
    """{size: bytes}: raw RGBA for the bitmap sizes, a PNG file for PNG_SIZE."""
    sizes = ", ".join(str(s) for s in (*BITMAP_SIZES, PNG_SIZE))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        page = Path(folder) / "draw.html"
        page.write_text(PAGE % (sizes, PNG_SIZE, base64.b64encode(svg).decode()), encoding="utf-8")
        dom = subprocess.run(
            [find_edge(), "--headless=new", "--disable-gpu", "--no-first-run",
             "--edge-skip-compat-layer-relaunch",  # else Edge relaunches and prints nothing
             f"--user-data-dir={Path(folder) / 'profile'}", "--virtual-time-budget=5000",
             "--dump-dom", page.as_uri()],
            capture_output=True, timeout=60, check=True).stdout.decode("utf-8", "replace")
    found = re.search(r"BEGIN\n(.*?)\nEND", dom.replace("\r", ""), re.S)
    if not found:
        raise SystemExit("Edge did not draw the logo")
    return {int(size): base64.b64decode(data)
            for size, data in (line.split(" ") for line in found[1].split("\n"))}


def bitmap_entry(size, rgba):
    """One icon image as a 32-bit bitmap: header, BGRA rows bottom up, empty mask."""
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = bytearray(rgba)
    pixels[0::4], pixels[2::4] = rgba[2::4], rgba[0::4]
    row = size * 4
    flipped = b"".join(bytes(pixels[y * row:(y + 1) * row]) for y in range(size - 1, -1, -1))
    mask = bytes((size + 31) // 32 * 4 * size)  # transparency comes from the alpha channel
    return header + flipped + mask


def icon_file(images):
    sizes = sorted(images)
    offset = 6 + 16 * len(sizes)
    directory, blobs = struct.pack("<HHH", 0, 1, len(sizes)), b""
    for size in sizes:
        blob = images[size] if size == PNG_SIZE else bitmap_entry(size, images[size])
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
        blobs += blob
    return directory + blobs


def main():
    (HERE / "ui" / "icon.ico").write_bytes(icon_file(draw(SOURCE.read_bytes())))
    shutil.copyfile(SOURCE, HERE / "ui" / "logo.svg")
    print("Wrote ui/icon.ico and ui/logo.svg")


if __name__ == "__main__":
    main()
