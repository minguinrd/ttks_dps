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
