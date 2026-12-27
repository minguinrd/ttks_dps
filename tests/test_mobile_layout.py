"""Phone layout: bottom tab bar, folded filters, ticket actions before the thread."""

import re

import pytest

from app.extensions import db
from app.models import Notification


def _tabbar(html):
    match = re.search(r'<nav class="tabbar.*?</nav>', html, re.DOTALL)
    return match.group(0) if match else None


@pytest.mark.parametrize(
    ("role", "links"),
    [
        ("user", ["/tickets/mine", "/tickets/new", "/notifications"]),
        ("agent", ["/tickets/mine", "/tickets/queue", "/tickets/new", "/notifications"]),
        ("admin", ["/tickets/mine", "/tickets/queue", "/tickets/new", "/notifications"]),
    ],
)
def test_tabbar_links_by_role(client, user_factory, login, role, links):
    login(client, user_factory(role=role))

    bar = _tabbar(client.get("/tickets/mine").get_data(as_text=True))

    assert re.findall(r'href="([^"]+)"', bar) == links
    assert re.search(r'href="/tickets/mine"\s+aria-current="page"', bar)
    assert bar.count("aria-current") == 1


def test_tabbar_absent_when_signed_out(client, db_schema):
    assert _tabbar(client.get("/auth/login").get_data(as_text=True)) is None


def test_tabbar_shows_unread_count(app, client, user_factory, login):
    user = user_factory()
    with app.app_context():
        db.session.add(Notification(user_id=user.id, message="Ping", url="/"))
        db.session.commit()
    login(client, user)

    bar = _tabbar(client.get("/tickets/mine").get_data(as_text=True))

    assert re.search(r'class="tab-badge"[^>]*>1<', bar)


def test_filter_button_counts_applied_filters(client, user_factory, login):
    login(client, user_factory(role="admin"))

    # The search box stays visible and sorting hides nothing: neither counts.
    for url, count in [
        ("/tickets/queue", None),
        ("/tickets/queue?q=x&sort=oldest", None),
        ("/tickets/queue?priority=high&assignee=me&q=x", "2"),
        ("/reports?priority=high", "1"),
        ("/admin/users?role=agent&q=x", "1"),
    ]:
        html = client.get(url).get_data(as_text=True)
        button = re.search(r"<button[^>]*sm-toggle.*?</button>", html, re.DOTALL).group(0)
        shown = re.search(r'class="count">(\d+)<', button)
        assert (shown.group(1) if shown else None) == count, url


def test_fold_buttons_point_at_existing_elements(client, user_factory, login, ticket_factory):
    admin = user_factory(role="admin")
    ticket = ticket_factory(admin)
    login(client, admin)

    for url in ("/tickets/queue", "/reports", "/admin/users", f"/tickets/{ticket.id}"):
        html = client.get(url).get_data(as_text=True)
        targets = re.findall(r'<button[^>]*sm-toggle[^>]*aria-controls="([^"]+)"', html)
        assert targets, url
        for target in targets:
            assert html.count(f'id="{target}"') == 1, (url, target)


def test_ticket_actions_come_before_the_thread(client, user_factory, login, ticket_factory):
    agent = user_factory(role="agent")
    ticket = ticket_factory(user_factory())
    login(client, agent)

    html = client.get(f"/tickets/{ticket.id}").get_data(as_text=True)

    # Source order, so reading and focus order match what a phone shows.
    assert html.index('id="desc-title"') < html.index('id="actions-title"')
    assert html.index('id="actions-title"') < html.index('id="thread-title"')
