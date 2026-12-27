"""Google sign-in account matching: find or create a user for a Google identity."""

import secrets

from app.extensions import db
from app.models import Role, User
from app.notifications import notify


class GoogleAuthError(Exception):
    """A Google identity cannot be safely mapped to an account (sub/email conflict)."""


def link_google_account(user: User, sub: str) -> None:
    """Attach the Google identity ``sub`` to the signed-in ``user`` and commit."""
    owner = db.session.scalar(db.select(User).filter_by(google_sub=sub))
    if owner is not None and owner.id != user.id:
        raise GoogleAuthError("Google account already linked to another user")
    if user.google_sub not in (None, sub):
        raise GoogleAuthError("user already linked to a different Google account")
    user.google_sub = sub
    db.session.commit()


def find_or_create_google_user(email: str, *, sub: str, name: str | None) -> tuple[User, bool]:
    """Match a Google identity to a user, creating an active user when new.

    Returns ``(user, created)``. The Google ``sub`` is the primary key of the
    identity: it wins over an email match. An email match is never linked or
    signed in: account emails are self-declared, so the account may belong to
    whoever typed that address first. It raises :class:`GoogleAuthError`; the
    owner links from the profile page instead (:func:`link_google_account`).
    A pending/suspended match is returned unlinked so the callback can show
    its specific refusal. Google proved the account, so new users are born ``active`` and land
    in the app immediately; all admins get a ``registered via Google``
    notification for visibility. Pre-existing accounts keep their status
    (pending stays refused by the callback). Commits the session.
    """
    user = db.session.scalar(db.select(User).filter_by(google_sub=sub))
    if user is not None:
        return user, False

    lowered = email.lower()
    user = db.session.scalar(db.select(User).filter(db.func.lower(User.email) == lowered))
    if user is not None:
        if user.google_sub is not None or user.is_active:
            raise GoogleAuthError("email belongs to an account not linked to this Google account")
        return user, False

    base = lowered.split("@", 1)[0]
    username, suffix = base, 1
    while db.session.scalar(db.select(User.id).filter_by(username=username)) is not None:
        suffix += 1
        username = f"{base}-{suffix}"

    user = User(
        username=username,
        full_name=name,
        email=lowered,
        status="active",
        role="user",
        department_id=None,
        google_sub=sub,
    )
    # A random password keeps password login impossible for auto-created
    # accounts until an admin sets one.
    user.set_password(secrets.token_urlsafe(32))
    db.session.add(user)
    # Every new account pings all admins: they keep visibility of newcomers
    # even though approval is gone. Existing users retrying Google never
    # reach this branch.
    admin_ids = db.session.scalars(db.select(User.id).where(User.role == Role.admin)).all()
    notify(
        admin_ids,
        f"New user {user.username} registered via Google.",
        "/admin/",
        key="New user {username} registered via Google.",
        params={"username": user.username},
    )
    db.session.commit()
    return user, True
