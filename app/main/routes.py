import json
from pathlib import Path
from uuid import uuid4

from flask import (
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    send_file,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required

from app.admin.forms import LOGO_TOO_LARGE_ERROR, BrandingForm
from app.branding import get_branding, get_setting
from app.extensions import db
from app.i18n import SUPPORTED, _
from app.main import main_bp
from app.main.forms import (
    AVATAR_TOO_LARGE_ERROR,
    AvatarForm,
    ChangePasswordForm,
    LanguageForm,
    ProfileForm,
)
from app.models import Notification, Role, User
from app.presence import online_users

LOGO_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
}


@main_bp.route("/")
@login_required
def index():
    # Hardcoded paths on purpose: the tickets routes land in a later task and
    # these exact paths are pinned by the spec, so no url_for here.
    if current_user.role == Role.user:
        return redirect("/tickets/mine")
    return redirect("/tickets/queue")


@main_bp.route("/healthz")
def healthz():
    """Liveness/readiness probe for Docker and load balancers (no auth, no session)."""
    db.session.execute(db.text("SELECT 1"))
    return {"status": "ok"}


@main_bp.route("/notifications")
@login_required
def notifications():
    rows = db.session.scalars(
        db.select(Notification)
        .where(Notification.user_id == current_user.id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
    ).all()
    return render_template("main/notifications.html", notifications=rows)


@main_bp.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
def notification_read(notification_id):
    notification = db.session.get(Notification, notification_id)
    if notification is None or notification.user_id != current_user.id:
        abort(404)
    notification.is_read = True
    db.session.commit()
    return redirect(notification.url)


@main_bp.route("/notifications/read-all", methods=["POST"])
@login_required
def notifications_read_all():
    db.session.execute(
        db.update(Notification)
        .where(Notification.user_id == current_user.id, Notification.is_read.is_(False))
        .values(is_read=True)
    )
    db.session.commit()
    flash(_("All notifications marked as read."), "success")
    return redirect(url_for("main.notifications"))


@main_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    form = ProfileForm(obj=current_user)
    if form.validate_on_submit():
        current_user.full_name = form.full_name.data
        current_user.email = form.email.data
        db.session.commit()
        flash(_("Profile updated."), "success")
        return redirect(url_for("main.profile"))
    return render_template(
        "main/profile.html",
        form=form,
        avatar_form=AvatarForm(),
        language_form=LanguageForm(formdata=None, obj=current_user),
    )


@main_bp.route("/profile/password", methods=["GET", "POST"])
@login_required
def profile_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        current_user.set_password(form.new_password.data)
        current_user.must_change_password = False
        db.session.commit()
        flash(_("Password changed."), "success")
        return redirect(url_for("main.index"))
    return render_template("main/profile_password.html", form=form)


@main_bp.route("/profile/language", methods=["POST"])
@login_required
def language_save():
    form = LanguageForm()
    if form.validate_on_submit() and form.language.data in SUPPORTED:
        current_user.language = form.language.data
        db.session.commit()
        flash(_("Language updated."), "success")
        return redirect(url_for("main.profile"))
    if not form.language.errors:
        form.language.errors = ["Not a valid choice."]
    return _render_profile(AvatarForm(), language_form=form)


@main_bp.route("/profile/avatar", methods=["POST"])
@login_required
def avatar_upload():
    form = AvatarForm()
    if form.validate_on_submit():
        avatar_dir = Path(current_app.config["AVATAR_DIR"])
        ext = Path(form.avatar.data.filename).suffix.lower().lstrip(".")
        filename = f"{uuid4().hex}.{ext}"
        old_path = current_user.avatar_path
        form.avatar.data.save(avatar_dir / filename)
        current_user.avatar_path = filename
        db.session.commit()
        if old_path:
            (avatar_dir / old_path).unlink(missing_ok=True)
        flash(_("Avatar updated."), "success")
        return redirect(url_for("main.profile"))
    return _render_profile(form)


@main_bp.route("/avatars/<int:user_id>")
@login_required
def serve_avatar(user_id):
    user = db.session.get(User, user_id)
    if user is None or not user.avatar_path:
        abort(404)
    return send_from_directory(current_app.config["AVATAR_DIR"], user.avatar_path)


@main_bp.route("/branding/logo")
def branding_logo():
    """Serve the deployed site logo; public, 404 until a logo is uploaded."""
    name = get_setting("logo_file")
    if not name or Path(name).name != name:
        # A missing or hostile ``logo_file`` row is treated as "no logo".
        abort(404)
    mimetype = LOGO_MIME_TYPES.get(Path(name).suffix.lower())
    if mimetype is None:
        abort(404)
    path = Path(current_app.config["DATA_DIR"]) / "branding" / name
    if not path.is_file():
        abort(404)
    response = send_file(path, mimetype=mimetype)
    # SVG logos can carry script: opened directly, they must not run in the
    # app's origin. A sandboxed, script-free CSP keeps them inert.
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    )
    return response


@main_bp.route("/manifest.webmanifest")
def manifest():
    """Serve the installable web app manifest; public, branding-aware."""
    branding = get_branding()
    shortcut_icon = {
        "src": url_for("static", filename="icons/icon-192.png"),
        "sizes": "192x192",
        "type": "image/png",
    }
    data = {
        # Stable install identity: without ``id`` Chrome derives one from
        # start_url, which re-keys the installed app if the URL ever changes.
        "id": "/",
        "name": branding["site_name"],
        "short_name": branding["site_name"],
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": branding["accent_color"],
        # Long-press menu of the installed app's icon.
        "shortcuts": [
            {"name": _("New ticket"), "url": url_for("tickets.new"), "icons": [shortcut_icon]},
            {"name": _("My Tickets"), "url": url_for("tickets.mine"), "icons": [shortcut_icon]},
        ],
        "icons": [
            {
                "src": url_for("static", filename="icons/icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": url_for("static", filename="icons/icon-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": url_for("static", filename="icons/icon-maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    response = Response(json.dumps(data, ensure_ascii=False), mimetype="application/manifest+json")
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@main_bp.route("/sw.js")
def service_worker():
    """Service worker at the root, so its scope covers the whole site; public."""
    body = render_template("sw.js", offline_page=render_template("offline.html"))
    return Response(body, mimetype="text/javascript", headers={"Cache-Control": "no-cache"})


@main_bp.route("/presence")
@login_required
def presence():
    """Who is online right now; polled by the navbar heartbeat."""
    users = [
        {
            "name": user.full_name or user.username,
            "avatar_src": (
                url_for("main.serve_avatar", user_id=user.id) if user.avatar_path else None
            ),
        }
        for user in online_users()
    ]
    return jsonify({"users": users})


def _render_profile(avatar_form, language_form=None):
    """Render the profile page; the profile form is display-only here (no request body)."""
    if language_form is None:
        language_form = LanguageForm(formdata=None, obj=current_user)
    return render_template(
        "main/profile.html",
        form=ProfileForm(formdata=None, obj=current_user),
        avatar_form=avatar_form,
        language_form=language_form,
    )


def avatar_upload_error_response():
    """Friendly "file too large" page for an oversized avatar upload.

    Also used by the app-level 413 handler: with CSRF enabled the body is
    rejected while CSRF reads the parsed form (before_request), before the
    route ever runs.
    """
    avatar_form = AvatarForm(formdata=None)
    avatar_form.avatar.errors = [AVATAR_TOO_LARGE_ERROR]
    return _render_profile(avatar_form)


def branding_upload_error_response():
    """Friendly "file too large" page for an oversized branding logo upload.

    Also used by the app-level 413 handler: with CSRF enabled the body is
    rejected while CSRF reads the parsed form (before_request), before the
    route ever runs. No branding state is written, so the form just gets the
    inline size error and the current settings.
    """
    branding_form = BrandingForm(formdata=None)
    branding_form.logo.errors = [LOGO_TOO_LARGE_ERROR]
    branding = get_branding()
    branding_form.site_name.data = branding["site_name"]
    branding_form.accent_color.data = branding["accent_color"]
    return render_template("admin/branding.html", form=branding_form)
