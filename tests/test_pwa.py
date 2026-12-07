"""PWA install support: icons, manifest, and head tags."""

import json
from pathlib import Path
from struct import unpack

from app.branding import set_setting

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
        # Q16 ImageMagick defaults to 16-bit PNGs; every toolchain downstream
        # (launchers, Google's WebAPK mint) expects standard 8-bit PNG.
        assert data[24] == 8, f"{name} is {data[24]}-bit, must be 8-bit"


def test_manifest_defaults_and_headers(client, app, db_schema):
    """Public route: the browser fetches the manifest with no session."""
    resp = client.get("/manifest.webmanifest")
    assert resp.status_code == 200
    assert resp.mimetype == "application/manifest+json"
    assert resp.headers["Cache-Control"] == "public, max-age=300"
    data = json.loads(resp.get_data(as_text=True))
    assert data["id"] == "/"
    assert data["name"] == "Tech Support"
    assert data["short_name"] == "Tech Support"
    assert data["start_url"] == "/"
    assert data["scope"] == "/"
    assert data["display"] == "standalone"
    assert data["background_color"] == "#ffffff"
    assert data["theme_color"] == "#0d6efd"
    assert "prefer_related_applications" not in data


def test_manifest_follows_branding(client, app, db_schema):
    with app.app_context():
        set_setting("site_name", "Acme IT")
        set_setting("accent_color", "#123456")
    data = json.loads(client.get("/manifest.webmanifest").get_data(as_text=True))
    assert data["name"] == "Acme IT"
    assert data["short_name"] == "Acme IT"
    assert data["theme_color"] == "#123456"


def test_manifest_hostile_site_name_still_valid_json(client, app, db_schema):
    raw = 'Acme "IT" <b>x</b>'
    with app.app_context():
        set_setting("site_name", raw)
    data = json.loads(client.get("/manifest.webmanifest").get_data(as_text=True))
    assert data["name"] == raw


def test_manifest_icons_resolve(client, app, db_schema):
    data = json.loads(client.get("/manifest.webmanifest").get_data(as_text=True))
    assert data["icons"], "manifest advertises no icons"
    for icon in data["icons"]:
        resp = client.get(icon["src"])
        assert resp.status_code == 200, icon["src"]
        assert resp.mimetype == "image/png"
        assert icon["type"] == "image/png"
    sizes = {icon["sizes"] for icon in data["icons"]}
    assert {"192x192", "512x512"} <= sizes
    assert any(icon.get("purpose") == "maskable" for icon in data["icons"])


def test_pwa_head_tags_rendered(client, app, db_schema):
    html = client.get("/auth/login").get_data(as_text=True)
    assert '<link rel="manifest" href="/manifest.webmanifest" />' in html
    assert (
        '<link\n      rel="apple-touch-icon"\n      sizes="180x180"\n'
        '      href="/static/icons/apple-touch-icon-180.png"\n    />' in html
    )
    assert '<meta name="apple-mobile-web-app-capable" content="yes" />' in html
    icon = client.get("/static/icons/apple-touch-icon-180.png")
    assert icon.status_code == 200
    assert icon.mimetype == "image/png"


def test_manifest_reachable_during_forced_password_change(
    client, app, db_schema, user_factory, login
):
    """Chrome fetches the manifest WITH cookies; the forced-password gate must
    not redirect it to HTML — that breaks install promotion mid-session."""
    user = user_factory(must_change_password=True)
    login(client, user)
    resp = client.get("/manifest.webmanifest")
    assert resp.status_code == 200
    assert resp.mimetype == "application/manifest+json"
