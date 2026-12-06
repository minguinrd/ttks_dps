"""PWA install support: icons, manifest, and head tags."""

import json
from pathlib import Path
from struct import unpack

ROOT = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT / "app" / "static" / "icons"

# Every icon the manifest or page head references, with its required size.
ICONS = {
    "icon-192.png": 192,
    "icon-512.png": 512,
    "icon-maskable-512.png": 512,
    "apple-touch-icon-180.png": 180,
}


def test_icon_files_have_required_dimensions():
    """Install criteria need real 192/512 PNGs; a wrong render fails silently."""
    for name, size in ICONS.items():
        data = (ICONS_DIR / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{name} is not a PNG"
        width, height = unpack(">II", data[16:24])
        assert (width, height) == (size, size), f"{name} is {width}x{height}"
