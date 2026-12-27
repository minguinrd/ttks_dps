import os
import time
from datetime import UTC, datetime

from flask import Flask, flash, g, redirect, request, session, url_for
from flask_login import current_user
from werkzeug.exceptions import Forbidden, RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

from app import (
    backup,
    models,  # noqa: F401  # register ORM mappers so Flask-Migrate can autogenerate
)
from app.admin import admin_bp
from app.auth import auth_bp
from app.backup import parse_backup_hour
from app.branding import get_branding
from app.cli import restore_backup, seed_admin
from app.config import Config
from app.extensions import csrf, db, login_manager, migrate, oauth
from app.i18n import SUPPORTED, _, translate
from app.main import main_bp
from app.main.routes import avatar_upload_error_response, branding_upload_error_response
from app.notifications import unread_count
from app.presence import online_users
from app.reports import reports_bp
from app.tickets import tickets_bp

# Endpoints a user with a pending forced password change may still reach.
# ``main.presence``: the password page's navbar server-renders the same list,
# so gating the JSON would only freeze the live refresh, not hide anything.
# ``main.manifest``: Chrome fetches the manifest WITH the session cookie —
# redirecting it to HTML breaks PWA install promotion mid-session.
# ``main.service_worker``: same reason, a redirected worker script is rejected.
PASSWORD_CHANGE_EXEMPT = {
    "static",
    "auth.logout",
    "main.profile_password",
    "main.presence",
    "main.manifest",
    "main.service_worker",
}
FORCED_PASSWORD_CHANGE_MESSAGE = _("You must change your password before continuing.")

# Baseline security headers for every response (a route may set its own first).
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if config:
        app.config.update(config)

    # Fail fast on configuration that would otherwise break at request time
    # (unsigned sessions) or silently (a dead backup scheduler thread).
    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY is not set; see .env.example")
    parse_backup_hour(app.config["BACKUP_HOUR"])

    if app.config["TRUSTED_PROXIES"]:
        hops = app.config["TRUSTED_PROXIES"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    os.makedirs(app.config["DATA_DIR"], exist_ok=True)
    os.makedirs(app.config["AVATAR_DIR"], exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    oauth.init_app(app)
    # Google sign-in is fully env-gated: without both values the button is
    # hidden and the /auth/google routes refuse with a generic flash. The
    # GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET config keys double as Authlib's
    # client credentials (its GOOGLE_* load_config convention).
    if app.config["GOOGLE_CLIENT_ID"] and app.config["GOOGLE_CLIENT_SECRET"]:
        oauth.register(
            "google",
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_kwargs={"scope": "openid email profile"},
        )

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(tickets_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(admin_bp)

    # Daily backup scheduler (app/backup.py). Never while testing: the test
    # suite must not spawn its thread (see tests/test_scaffold.py).
    if not app.testing:
        backup.start_scheduler(app)

    app.cli.add_command(seed_admin)
    app.cli.add_command(restore_backup)

    @app.context_processor
    def inject_branding():
        # Deploy-wide branding (site name, accent color, logo) for every template.
        return {"branding": get_branding()}

    @app.context_processor
    def inject_notification_helpers():
        # Lets templates call ``unread_count(current_user)`` for the navbar badge.
        return {"unread_count": unread_count}

    @app.context_processor
    def inject_presence():
        # Navbar presence item: same helper the /presence endpoint serves.
        return {"online_users": online_users}

    @app.context_processor
    def inject_google_enabled():
        # Gates the "Sign in with Google" button on the login page.
        return {
            "google_enabled": bool(
                app.config["GOOGLE_CLIENT_ID"] and app.config["GOOGLE_CLIENT_SECRET"]
            )
        }

    # ``_`` resolves the locale per request (translate reads ``g.locale`` at
    # call time), so it must never be bound to a locale at import time.
    app.jinja_env.globals["_"] = lambda s, **kw: translate(s, **kw)

    @app.before_request
    def set_request_locale():
        # Display language for this request (app.i18n reads g.locale). Anonymous
        # users get the default locale — no browser detection. Static files skip
        # the work entirely; nothing template-rendered ever runs for them.
        if request.endpoint == "static":
            return
        if current_user.is_authenticated and current_user.language in SUPPORTED:
            g.locale = current_user.language
        else:
            g.locale = "es"

    @app.before_request
    def record_last_seen():
        # Presence heartbeat: any authenticated request counts as activity,
        # written at most once per 55s (signed session key, no DB read on the
        # common path). Registered after login_manager.init_app (current_user
        # is resolved) and before the forced-password gate so blocked users
        # still count as online. Static files never count.
        if request.endpoint == "static" or not current_user.is_authenticated:
            return
        now = time.time()
        last = session.get("_last_ping")
        if last is None or now - last >= 55:
            current_user.last_seen = datetime.now(UTC)
            db.session.commit()
            session["_last_ping"] = now

    # CSRF must be initialised AFTER the locale hook: Flask runs before_request
    # hooks in registration order, and CSRF rejects oversized bodies (413) while
    # parsing the form — before later hooks run. Registering it here keeps
    # g.locale set for the 413 error handler's translated messages.
    csrf.init_app(app)

    @app.before_request
    def force_password_change():
        if (
            current_user.is_authenticated
            and current_user.must_change_password
            and request.endpoint not in PASSWORD_CHANGE_EXEMPT
        ):
            flash(_(FORCED_PASSWORD_CHANGE_MESSAGE), "warning")
            return redirect(url_for("main.profile_password"))

    @app.after_request
    def set_security_headers(response):
        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        return response

    @app.errorhandler(RequestEntityTooLarge)
    def handle_request_too_large(error):
        # Bodies over MAX_CONTENT_LENGTH are rejected while the body is being
        # parsed — by CSRF (before_request) — before the route decorators run,
        # so the auth and forced-change gates must be reapplied here first.
        if not current_user.is_authenticated:
            return login_manager.unauthorized()
        if current_user.must_change_password:
            flash(_(FORCED_PASSWORD_CHANGE_MESSAGE), "warning")
            return redirect(url_for("main.profile_password"))
        # Show the upload form error for avatar/logo uploads; other endpoints
        # keep werkzeug's default 413.
        if request.endpoint == "main.avatar_upload":
            return avatar_upload_error_response()
        if request.endpoint == "admin.branding":
            # The route's @role_required never runs (CSRF rejects the body in
            # before_request first), so the admin gate is reapplied here.
            # abort() is not an option inside an error handler — exceptions
            # raised from error handlers surface as 500s — so the 403 response
            # is returned directly, matching abort(403)'s output.
            if current_user.role != "admin":
                return Forbidden().get_response()
            return branding_upload_error_response()
        return error.get_response()

    return app
