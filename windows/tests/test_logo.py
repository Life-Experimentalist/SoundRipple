"""The app's logo files are the repository's logo."""
import struct
from pathlib import Path

WINDOWS = Path(__file__).parent.parent


def test_the_page_logo_is_a_copy_of_the_repository_logo():
    assert (WINDOWS / "ui" / "logo.svg").read_text() == (WINDOWS.parent / "logo.svg").read_text()


def test_the_icon_has_every_size_windows_asks_for():
    data = (WINDOWS / "ui" / "icon.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind) == (0, 1)
    sizes = []
    for i in range(count):
        width, height, _, _, _, bits, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        assert width == height and bits == 32 and offset + length <= len(data)
        sizes.append(width or 256)
    assert sizes == [16, 20, 24, 32, 40, 48, 64, 256]
