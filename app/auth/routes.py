from urllib.parse import urlsplit

from flask import current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from app.auth import auth_bp
from app.auth.forms import GoogleDepartmentForm, LoginForm, RegisterForm
from app.auth.google_login import create_google_user, find_google_user, link_google_account
from app.extensions import db, oauth
from app.i18n import _
from app.models import Department, Role, User
from app.notifications import notify

# Pinned refusal strings (shared by the password and Google login paths).
PENDING_MESSAGE = _("Your account is awaiting admin approval.")
SUSPENDED_MESSAGE = _("This account has been suspended. Contact the administrator.")
# Generic message for every Google sign-in failure (config missing, bad state,
# unverified email, identity conflict, third-party errors): never leak which.
GOOGLE_FAILURE_MESSAGE = _(
    "Google sign-in failed. Please try again or use your username and password."
)
GOOGLE_LINK_FAILURE_MESSAGE = _("Could not connect the Google account. Please try again.")


# Checked against when the username does not exist, so a failed login costs the
# same hashing work either way and response time does not reveal valid names.
_DUMMY_PASSWORD_HASH = generate_password_hash("dummy-password-for-timing")


def _safe_next_url() -> str | None:
    """``?next=`` (set by Flask-Login's login redirect) if it is a local path.

    Only same-site absolute paths are accepted ("/tickets/5"); anything with a
    scheme or host, or a protocol-relative ``//host``, is an open redirect.
    """
    target = request.args.get("next", "")
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


def _google_configured() -> bool:
    return bool(
        current_app.config["GOOGLE_CLIENT_ID"] and current_app.config["GOOGLE_CLIENT_SECRET"]
    )


def _google_failure(linking: bool = False):
    db.session.rollback()
    flash(_(GOOGLE_LINK_FAILURE_MESSAGE if linking else GOOGLE_FAILURE_MESSAGE), "danger")
    return redirect(url_for("main.profile" if linking else "auth.login"))


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    form = RegisterForm()
    if form.validate_on_submit():
        user = User(
            username=form.username.data,
            full_name=form.full_name.data,
            email=form.email.data,
            department_id=int(form.department.data) if form.department.data else None,
            status="pending",
            role="user",
        )
        user.set_password(form.password.data)
        db.session.add(user)
        # Every new pending registration pings all admins (the /admin/ panel
        # is where approvals happen).
        admin_ids = db.session.scalars(db.select(User.id).where(User.role == Role.admin)).all()
        notify(
            admin_ids,
            f"New user {user.username} is awaiting approval.",
            "/admin/",
            key="New user {username} is awaiting approval.",
            params={"username": user.username},
        )
        db.session.commit()
        return redirect(url_for("auth.pending"))
    return render_template("auth/register.html", form=form)


@auth_bp.route("/pending")
def pending():
    return render_template("auth/pending.html")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    # Back at the sign-in page: a Google sign-up left half-way is over.
    session.pop("google_signup", None)
    form = LoginForm()
    if form.validate_on_submit():
        user = db.session.scalar(db.select(User).filter_by(username=form.username.data))
        if user is None:
            check_password_hash(_DUMMY_PASSWORD_HASH, form.password.data)
            flash(_("Invalid username or password."), "danger")
        elif not user.check_password(form.password.data):
            flash(_("Invalid username or password."), "danger")
        elif user.status == "pending":
            flash(_(PENDING_MESSAGE), "warning")
        elif user.status == "suspended":
            flash(_(SUSPENDED_MESSAGE), "danger")
        else:
            login_user(user)
            return redirect(_safe_next_url() or url_for("main.index"))
    return render_template("auth/login.html", form=form)


@auth_bp.route("/google")
def google():
    # A plain sign-in must not complete a link someone started and abandoned.
    session.pop("google_link_user", None)
    return _redirect_to_google()


@auth_bp.route("/google/link", methods=["POST"])
@login_required
def google_link():
    """Start linking a Google account to the signed-in user (profile page)."""
    session["google_link_user"] = current_user.id
    return _redirect_to_google(linking=True)


def _redirect_to_google(linking: bool = False):
    if not _google_configured():
        return _google_failure(linking)
    google_client = oauth.create_client("google")
    try:
        # Same third-party boundary as the callback: OIDC discovery or redirect
        # construction failures collapse into the generic message, not a 500.
        return google_client.authorize_redirect(url_for("auth.google_callback", _external=True))
    except Exception:
        current_app.logger.exception("Google sign-in redirect failed")
        return _google_failure(linking)


@auth_bp.route("/google/callback")
def google_callback():
    link_user_id = session.pop("google_link_user", None)
    linking = current_user.is_authenticated and current_user.id == link_user_id
    if not _google_configured():
        return _google_failure(linking)
    google_client = oauth.create_client("google")
    try:
        # Plan-mandated third-party/error boundary: the token exchange, the
        # userinfo parsing and the account matching all collapse into the one
        # generic failure flash (identity conflicts included) instead of a 500.
        token = google_client.authorize_access_token()
        userinfo = token.get("userinfo") or google_client.parse_id_token(token)
        if not (userinfo.get("email_verified") and userinfo.get("sub") and userinfo.get("email")):
            return _google_failure(linking)
        if linking:
            link_google_account(current_user, userinfo["sub"])
            flash(_("Google account connected."), "success")
            return redirect(url_for("main.profile"))
        identity = {key: userinfo.get(key) for key in ("email", "sub", "name")}
        user = find_google_user(identity["email"], sub=identity["sub"])
        if user is None:
            if db.session.scalar(db.select(Department.id).limit(1)) is not None:
                # No account until a department is chosen. The session cookie is
                # signed, so the verified identity cannot be altered meanwhile.
                session["google_signup"] = identity
                return redirect(url_for("auth.google_department"))
            user = create_google_user(**identity, department_id=None)
    except Exception:
        current_app.logger.exception("Google sign-in callback failed")
        return _google_failure(linking)
    return _finish_google_sign_in(user)


@auth_bp.route("/google/department", methods=["GET", "POST"])
def google_department():
    """Last step of a Google sign-up: choose a department, then create the user."""
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))
    identity = session.get("google_signup")
    if identity is None:
        return _google_failure()
    form = GoogleDepartmentForm()
    if not form.validate_on_submit():
        return render_template("auth/google_department.html", form=form, email=identity["email"])
    session.pop("google_signup")
    try:
        # Matched again: an account may have appeared since the callback.
        user = find_google_user(identity["email"], sub=identity["sub"]) or create_google_user(
            **identity, department_id=int(form.department.data)
        )
    except Exception:
        current_app.logger.exception("Google sign-up failed")
        return _google_failure()
    return _finish_google_sign_in(user)


def _finish_google_sign_in(user: User):
    """Status gate: refusals show their pinned message, only active users get a session."""
    if user.status == "pending":
        flash(_(PENDING_MESSAGE), "warning")
        return redirect(url_for("auth.pending"))
    if user.status == "suspended":
        flash(_(SUSPENDED_MESSAGE), "danger")
        return redirect(url_for("auth.login"))
    login_user(user)
    return redirect(url_for("main.index"))


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))
