"""Google sign-in: env-gated button, OAuth callback, active auto-create."""

from urllib.parse import parse_qs, urlparse

import pytest

from app import create_app
from app.extensions import db
from app.models import Department, Notification, User

PENDING_MESSAGE = "Tu cuenta está pendiente de aprobación del administrador."
SUSPENDED_MESSAGE = "Esta cuenta ha sido suspendida. Contacta con el administrador."
GOOGLE_FAILURE_MESSAGE = (
    "No se pudo iniciar sesión con Google. Inténtalo de nuevo o usa tu "
    "nombre de usuario y contraseña."
)


@pytest.fixture()
def google_app(tmp_path):
    """Like the shared ``app`` fixture, but with Google OAuth configured.

    Points at the same ``test.db`` so rows seeded through ``user_factory``
    (which runs on the shared ``app``) are visible to the Google flow.
    """
    avatars = tmp_path / "avatars"
    avatars.mkdir(exist_ok=True)
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path}/test.db",
            "WTF_CSRF_ENABLED": False,
            "AVATAR_DIR": str(avatars),
            "GOOGLE_CLIENT_ID": "test-client",
            "GOOGLE_CLIENT_SECRET": "test-secret",
        }
    )


def stub_google(monkeypatch, *, email, sub, name=None, email_verified=True):
    """Stub the Authlib token exchange to return a fixed Google userinfo."""
    from app.extensions import oauth

    userinfo = {
        "email": email,
        "sub": sub,
        "name": name,
        "email_verified": email_verified,
    }

    def _authorize_access_token(**kwargs):
        return {"userinfo": dict(userinfo)}

    monkeypatch.setattr(oauth.google, "authorize_access_token", _authorize_access_token)


def test_google_button_hidden_without_config(client):
    resp = client.get("/auth/login")

    assert resp.status_code == 200
    assert "Sign in with Google" not in resp.get_data(as_text=True)


def test_google_button_shown_with_config(google_app):
    client = google_app.test_client()

    resp = client.get("/auth/login")

    html = resp.get_data(as_text=True)
    assert "Iniciar sesión con Google" in html
    assert "/auth/google" in html


def test_register_page_offers_google_only_when_configured(client, google_app, db_schema):
    assert 'href="/auth/google"' not in client.get("/auth/register").get_data(as_text=True)

    html = google_app.test_client().get("/auth/register").get_data(as_text=True)
    assert 'href="/auth/google"' in html
    assert "Registrarse con Google" in html


def test_google_login_redirects_to_google(google_app, monkeypatch):
    from app.extensions import oauth

    # Stub the OIDC discovery fetch at the Authlib client: the authorize URL
    # itself is built locally, no network I/O.
    monkeypatch.setattr(
        oauth.google,
        "load_server_metadata",
        lambda: {"authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth"},
    )
    client = google_app.test_client()

    resp = client.get("/auth/google")

    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert "accounts.google.com" in location
    query = parse_qs(urlparse(location).query)
    assert "/auth/google/callback" in query["redirect_uri"][0]


def test_google_redirect_failure_returns_generic_error(google_app, monkeypatch):
    from app.extensions import oauth

    # Discovery failure (e.g. Google unreachable): the route must fall back to
    # the generic message instead of raising a 500.
    def _discovery_boom(**kwargs):
        raise RuntimeError("OIDC discovery failed")

    monkeypatch.setattr(oauth.google, "load_server_metadata", _discovery_boom)
    client = google_app.test_client()

    resp = client.get("/auth/google")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/auth/login"
    page = client.get("/auth/login")
    assert GOOGLE_FAILURE_MESSAGE in page.get_data(as_text=True)


def test_google_new_email_creates_active_user(app, google_app, db_schema, monkeypatch):
    stub_google(monkeypatch, email="New.Person@Example.com", sub="g-1", name="New Person")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/"
    with app.app_context():
        user = db.session.scalar(db.select(User).filter_by(email="new.person@example.com"))
        assert user is not None
        assert user.status == "active"
        assert user.role == "user"
        assert user.department_id is None
        assert user.google_sub == "g-1"
        assert user.username == "new.person"
    with client.session_transaction() as sess:
        assert sess.get("_user_id") == str(user.id)


# Loophole lock: a password-registered PENDING account must stay refused at the
# Google callback — never activated by signing in with Google. Also covers
# pending users created by the pre-auto-approval code. Do not delete as stale.
def test_pending_google_user_refused_on_login(app, google_app, user_factory, monkeypatch):
    user_factory(username="pendy", email="pendy@example.com", status="pending")
    stub_google(monkeypatch, email="pendy@example.com", sub="g-2")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback", follow_redirects=True)

    assert PENDING_MESSAGE in resp.get_data(as_text=True)
    with client.session_transaction() as sess:
        assert "_user_id" not in sess


def test_suspended_google_user_refused(app, google_app, user_factory, monkeypatch):
    user_factory(username="susy", email="susy@example.com", status="suspended")
    stub_google(monkeypatch, email="susy@example.com", sub="g-3")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback", follow_redirects=True)

    assert SUSPENDED_MESSAGE in resp.get_data(as_text=True)
    with client.session_transaction() as sess:
        assert "_user_id" not in sess


# Account emails are self-declared: whoever registered with someone else's
# address must not receive that person's Google sign-ins. Do not relax this to
# an automatic link; linking goes through the profile page.
def test_email_match_never_links_or_logs_in(app, google_app, user_factory, monkeypatch):
    user = user_factory(username="amy", email="amy@example.com", status="active")
    stub_google(monkeypatch, email="amy@example.com", sub="g-4")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback", follow_redirects=True)

    assert GOOGLE_FAILURE_MESSAGE in resp.get_data(as_text=True)
    with client.session_transaction() as sess:
        assert "_user_id" not in sess
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(User.id))) == 1
        assert db.session.get(User, user.id).google_sub is None


def test_pending_email_match_is_not_linked(app, google_app, user_factory, monkeypatch):
    # A link made while pending would become a working login once approved.
    user = user_factory(username="pat", email="pat@example.com", status="pending")
    stub_google(monkeypatch, email="pat@example.com", sub="g-9")

    google_app.test_client().get("/auth/google/callback")

    with app.app_context():
        assert db.session.get(User, user.id).google_sub is None


def _start_link(client, monkeypatch):
    """POST the profile page's "Connect Google account" form (no network I/O)."""
    from app.extensions import oauth

    monkeypatch.setattr(
        oauth.google,
        "load_server_metadata",
        lambda: {"authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth"},
    )
    return client.post("/auth/google/link")


def test_profile_link_then_google_login(app, google_app, user_factory, login, monkeypatch):
    # The Google address may differ from the account's email.
    user = user_factory(username="lin", email="lin@example.com")
    stub_google(monkeypatch, email="lin.personal@example.com", sub="g-10")
    client = google_app.test_client()
    login(client, user)
    assert 'action="/auth/google/link"' in client.get("/profile").get_data(as_text=True)

    started = _start_link(client, monkeypatch)
    assert "accounts.google.com" in started.headers["Location"]
    resp = client.get("/auth/google/callback")

    assert resp.headers["Location"] == "/profile"
    with app.app_context():
        assert db.session.get(User, user.id).google_sub == "g-10"
    assert 'action="/auth/google/link"' not in client.get("/profile").get_data(as_text=True)

    fresh = google_app.test_client()
    fresh.get("/auth/google/callback")
    with fresh.session_transaction() as sess:
        assert sess.get("_user_id") == str(user.id)


def test_link_refuses_google_account_of_another_user(
    app, google_app, user_factory, login, monkeypatch
):
    owner = user_factory(username="owner", google_sub="g-11")
    user = user_factory(username="other")
    stub_google(monkeypatch, email="owner@example.com", sub="g-11")
    client = google_app.test_client()
    login(client, user)

    _start_link(client, monkeypatch)
    resp = client.get("/auth/google/callback")

    assert resp.headers["Location"] == "/profile"
    # Already signed in: the sign-in advice ("use your password") makes no sense.
    page = client.get("/profile").get_data(as_text=True)
    assert "Could not connect the Google account. Please try again." in page
    assert "Google sign-in failed" not in page
    with client.session_transaction() as sess:
        assert sess.get("_user_id") == str(user.id)
    with app.app_context():
        assert db.session.get(User, user.id).google_sub is None
        assert db.session.get(User, owner.id).google_sub == "g-11"


def test_abandoned_link_does_not_capture_later_sign_in(
    app, google_app, user_factory, login, monkeypatch
):
    # Shared browser: a link started but never finished, then a plain Google
    # sign-in by someone else must not attach to the first person's account.
    user = user_factory(username="first")
    stub_google(monkeypatch, email="second@example.com", sub="g-12")
    client = google_app.test_client()
    login(client, user)

    _start_link(client, monkeypatch)
    client.get("/auth/google")
    client.get("/auth/google/callback")

    with app.app_context():
        assert db.session.get(User, user.id).google_sub is None


def test_link_requires_login(app, google_app, db_schema):
    resp = google_app.test_client().post("/auth/google/link")

    assert resp.status_code == 302
    assert resp.headers["Location"].startswith("/auth/login")


def test_sub_preferred_over_email(app, google_app, user_factory, monkeypatch):
    user = user_factory(username="linked", email="linked@example.com", google_sub="sub-A")
    stub_google(monkeypatch, email="someone-else@example.com", sub="sub-A")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/"
    with client.session_transaction() as sess:
        assert sess.get("_user_id") == str(user.id)
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(User.id))) == 1


def test_unverified_email_rejected(app, google_app, db_schema, monkeypatch):
    stub_google(monkeypatch, email="eve@example.com", sub="g-5", email_verified=False)
    client = google_app.test_client()

    resp = client.get("/auth/google/callback", follow_redirects=True)

    assert GOOGLE_FAILURE_MESSAGE in resp.get_data(as_text=True)
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(User.id))) == 0


def test_username_collision_gets_suffix(app, google_app, user_factory, monkeypatch):
    user_factory(username="dup", email="someone@example.com", status="active")
    stub_google(monkeypatch, email="dup@example.com", sub="g-6")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback")

    assert resp.status_code == 302
    with app.app_context():
        created = db.session.scalar(db.select(User).filter_by(google_sub="g-6"))
        assert created is not None
        assert created.username == "dup-2"
        assert created.status == "active"


def test_state_mismatch_rejected(app, google_app, db_schema):
    client = google_app.test_client()

    resp = client.get("/auth/google/callback", follow_redirects=True)

    assert GOOGLE_FAILURE_MESSAGE in resp.get_data(as_text=True)
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(User.id))) == 0
    with client.session_transaction() as sess:
        assert "_user_id" not in sess


def test_google_routes_without_config(client):
    for path in ("/auth/google", "/auth/google/callback"):
        resp = client.get(path)

        assert resp.status_code == 302
        assert resp.headers["Location"] == "/auth/login"
        page = client.get("/auth/login")
        assert GOOGLE_FAILURE_MESSAGE in page.get_data(as_text=True)


def test_google_new_user_notifies_admins(app, google_app, user_factory, monkeypatch):
    admin = user_factory(username="g-admin", role="admin")
    user_factory(username="g-bystander")
    stub_google(monkeypatch, email="New.Person@Example.com", sub="g-7", name="New Person")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback")

    assert resp.status_code == 302
    # Same ping as self-registration: every admin, nobody else.
    with app.app_context():
        rows = db.session.scalars(db.select(Notification).order_by(Notification.id)).all()
        assert [row.user_id for row in rows] == [admin.id]
        assert rows[0].message == "New user new.person registered via Google."
        assert rows[0].url == "/admin/"
        assert rows[0].ticket_id is None
        assert rows[0].is_read is False


def test_google_retry_does_not_notify_again(app, google_app, user_factory, monkeypatch):
    admin = user_factory(username="g-admin-retry", role="admin")
    stub_google(monkeypatch, email="re.retry@example.com", sub="g-8")
    client = google_app.test_client()

    client.get("/auth/google/callback")  # first sign-in creates the user
    with app.app_context():
        rows = db.session.scalars(db.select(Notification).filter_by(user_id=admin.id)).all()
        assert len(rows) == 1
        # Mark read first: notify() dedupes identical *unread* rows, so a read
        # row must not shield a regression that pings on every retry.
        for row in rows:
            row.is_read = True
        db.session.commit()

    client.get("/auth/google/callback")  # returning user retries Google

    with app.app_context():
        rows = db.session.scalars(db.select(Notification).filter_by(user_id=admin.id)).all()
        assert len(rows) == 1  # no additional notification


def test_google_sub_conflict_refused(app, google_app, user_factory, monkeypatch):
    user = user_factory(username="linky", email="linky@example.com", google_sub="sub-1")
    stub_google(monkeypatch, email="linky@example.com", sub="sub-2")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback", follow_redirects=True)

    assert resp.status_code == 200
    assert GOOGLE_FAILURE_MESSAGE in resp.get_data(as_text=True)
    with client.session_transaction() as sess:
        assert "_user_id" not in sess
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(User.id))) == 1
        stored = db.session.get(User, user.id)
        assert stored.google_sub == "sub-1"


@pytest.fixture()
def sales_id(app, db_schema):
    with app.app_context():
        department = Department(name="Ventas")
        db.session.add(department)
        db.session.commit()
        return department.id


def _user_count(app):
    with app.app_context():
        return db.session.scalar(db.select(db.func.count(User.id)))


def test_new_google_user_must_choose_department(app, google_app, sales_id, monkeypatch):
    stub_google(monkeypatch, email="dep@example.com", sub="g-20", name="Dep")
    client = google_app.test_client()

    resp = client.get("/auth/google/callback")

    assert resp.headers["Location"] == "/auth/google/department"
    page = client.get("/auth/google/department").get_data(as_text=True)
    assert "Ventas" in page
    assert "dep@example.com" in page

    # Empty or unknown choices are refused; no account and no session yet.
    for choice in ("", "999"):
        assert (
            client.post("/auth/google/department", data={"department": choice}).status_code == 200
        )
    assert client.get("/tickets/mine").headers["Location"].startswith("/auth/login")
    assert _user_count(app) == 0

    resp = client.post("/auth/google/department", data={"department": str(sales_id)})

    assert resp.headers["Location"] == "/"
    with app.app_context():
        user = db.session.scalar(db.select(User).filter_by(google_sub="g-20"))
        assert (user.department_id, user.status, user.full_name) == (sales_id, "active", "Dep")
    with client.session_transaction() as sess:
        assert sess.get("_user_id") == str(user.id)
        assert "google_signup" not in sess


def test_returning_google_user_skips_department_step(
    app, google_app, sales_id, user_factory, monkeypatch
):
    user_factory(username="back", google_sub="g-21")
    stub_google(monkeypatch, email="back@example.com", sub="g-21")

    resp = google_app.test_client().get("/auth/google/callback")

    assert resp.headers["Location"] == "/"


def test_department_step_needs_a_google_sign_up(app, google_app, sales_id, monkeypatch):
    client = google_app.test_client()
    data = {"department": str(sales_id)}

    assert client.post("/auth/google/department", data=data).headers["Location"] == "/auth/login"

    # Going back to the sign-in page abandons the sign-up.
    stub_google(monkeypatch, email="gone@example.com", sub="g-22")
    client.get("/auth/google/callback")
    client.get("/auth/login")
    assert client.post("/auth/google/department", data=data).headers["Location"] == "/auth/login"
    assert _user_count(app) == 0


def test_department_step_rechecks_the_email(app, google_app, sales_id, user_factory, monkeypatch):
    # Someone registers the same address while the department page is open.
    stub_google(monkeypatch, email="race@example.com", sub="g-23")
    client = google_app.test_client()
    client.get("/auth/google/callback")
    user_factory(username="race", email="race@example.com")

    resp = client.post("/auth/google/department", data={"department": str(sales_id)})

    assert resp.headers["Location"] == "/auth/login"
    assert _user_count(app) == 1
