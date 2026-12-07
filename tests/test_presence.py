"""Online presence: heartbeat, endpoint, and navbar display."""

from datetime import UTC, datetime, timedelta

from app.extensions import db
from app.models import User


def _utcnow_naive() -> datetime:
    """UTC now with tz stripped — SQLite reads come back naive."""
    return datetime.now(UTC).replace(tzinfo=None)


def test_heartbeat_stamps_authenticated_user(app, db_schema, client, login, user_factory):
    user = user_factory()
    login(client, user)
    client.get("/")
    with app.app_context():
        stored = db.session.get(User, user.id).last_seen
    assert stored is not None
    assert abs(stored - _utcnow_naive()) < timedelta(minutes=1)


def test_heartbeat_throttled_within_window(app, db_schema, client, login, user_factory):
    user = user_factory()
    login(client, user)
    client.get("/")  # first stamp, sets session _last_ping
    # Naive, like every value read back from SQLite.
    stale = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    with app.app_context():
        db.session.get(User, user.id).last_seen = stale
        db.session.commit()
    client.get("/")  # inside 55s: session key fresh → no write
    with app.app_context():
        stored = db.session.get(User, user.id).last_seen
    assert stored == stale


def test_heartbeat_skips_anonymous(app, db_schema, client, user_factory):
    user = user_factory()
    client.get("/auth/login")
    with app.app_context():
        assert db.session.get(User, user.id).last_seen is None


def test_heartbeat_runs_before_password_change_gate(app, db_schema, client, login, user_factory):
    user = user_factory(must_change_password=True)
    login(client, user)
    resp = client.get("/")
    assert resp.status_code == 302
    assert resp.location.endswith("/profile/password")
    with app.app_context():
        assert db.session.get(User, user.id).last_seen is not None


def test_presence_excludes_stale_and_null_users(app, db_schema, client, login, user_factory):
    now = datetime.now(UTC)
    user_factory(full_name="Ana Zeta", last_seen=now)
    user_factory(full_name="Beto Yksi", last_seen=now - timedelta(minutes=10))
    user_factory(full_name="Caro Nula")  # last_seen NULL: migrated user
    viewer = user_factory(full_name="Vera Unoa")
    login(client, viewer)
    data = client.get("/presence").get_json()
    names = [u["name"] for u in data["users"]]
    assert names == ["Ana Zeta", "Vera Unoa"]  # fresh only, name-ordered
    assert all(set(u) == {"name", "avatar_src"} for u in data["users"])


def test_presence_requires_login(app, db_schema, client):
    resp = client.get("/presence")
    assert resp.status_code == 302
    assert "/auth/login" in resp.location


def test_presence_avatar_src(app, db_schema, client, login, user_factory):
    with_avatar = user_factory(
        full_name="Con Foto",
        avatar_path="x.png",
        last_seen=datetime.now(UTC),
    )
    viewer = user_factory()
    login(client, viewer)
    data = client.get("/presence").get_json()
    by_name = {u["name"]: u for u in data["users"]}
    assert by_name["Con Foto"]["avatar_src"] == f"/avatars/{with_avatar.id}"
    assert by_name[viewer.full_name or viewer.username]["avatar_src"] is None


def test_navbar_shows_presence_for_authenticated_user(app, db_schema, client, login, user_factory):
    user = user_factory(full_name="Nia Online")
    login(client, user)
    # "/" redirects authenticated users to /tickets/mine — follow it to the navbar.
    html = client.get("/", follow_redirects=True).get_data(as_text=True)
    assert 'id="presence-count"' in html
    section = html.split('id="presence-list"')[1].split("</ul>")[0]
    assert "Nia Online" in section


def test_navbar_hides_presence_for_anonymous(app, db_schema, client):
    html = client.get("/auth/login").get_data(as_text=True)
    assert 'id="presence-count"' not in html
    assert "presence-list" not in html


def test_presence_reachable_during_forced_password_change(
    app, db_schema, client, login, user_factory
):
    # The password-change page server-renders the same list in its navbar, so
    # gating the JSON endpoint hides nothing — it only freezes the live refresh.
    user = user_factory(must_change_password=True)
    login(client, user)
    resp = client.get("/presence")
    assert resp.status_code == 200
    names = [u["name"] for u in resp.get_json()["users"]]
    assert (user.full_name or user.username) in names  # heartbeat stamped them
