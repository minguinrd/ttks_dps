"""Online presence: who has been active within the presence window."""

from datetime import UTC, datetime, timedelta

from app.extensions import db
from app.models import User

ONLINE_WINDOW = timedelta(minutes=5)


def online_users() -> list[User]:
    """Users seen within ``ONLINE_WINDOW``, ordered by display name."""
    cutoff = datetime.now(UTC) - ONLINE_WINDOW
    return list(
        db.session.scalars(
            db.select(User)
            .where(User.last_seen > cutoff)
            .order_by(db.func.coalesce(User.full_name, User.username).asc())
        )
    )
