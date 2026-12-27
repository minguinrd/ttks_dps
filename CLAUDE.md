# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Stack, commands, layout, env vars and general gotchas live in the shared agent notes; update them there, not here:

@AGENTS.md

## More commands

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # if .venv/ is missing
.venv/bin/pytest -q tests/test_ticket_actions.py                         # one file
.venv/bin/pytest -q tests/test_ticket_actions.py::test_claim_open_ticket # one test
.venv/bin/flask --app wsgi db migrate -m "message"                       # new migration
```

The full suite takes about a minute.

## Architecture

### Request pipeline (`app/__init__.py`)

`before_request` hooks run in registration order, and the order matters: locale → presence heartbeat → CSRF → forced password change. CSRF is initialised after the locale hook on purpose, because it parses the body and is where oversized uploads fail with 413. View decorators have not run at that point, so the 413 handler reapplies the login, password-change and admin checks itself. A new upload endpoint that wants a friendly 413 needs a branch there.

While `must_change_password` is set, every endpoint not in `PASSWORD_CHANGE_EXEMPT` redirects to the password page.

### Ticket actions (`app/tickets/routes.py`)

Every action route has the same shape: `_visible_ticket_or_404` → role/participant check (403) → `Ticket` transition method, catching `InvalidTransition` → `notify(...)` → one `db.session.commit()` → flash and redirect. Neither the transition methods nor `notify` commit; the route does.

- Regular users get 404, not 403, for tickets they neither requested nor are assigned.
- Internal notes are filtered out server-side in `_render_detail` and never notify anyone.
- Transitions write their own system comment.
- List pages start from `Ticket.list_query()`, which eager-loads what the rows render.

### Text stored in English, translated on render

System comments and notifications outlive the actor's locale, so rows hold English and are translated for each reader:

- System comments: the stored sentence is matched against `{placeholder}` keys in the catalog. A new event sentence needs an `N_()` entry in `SYSTEM_EVENT_KEYS`.
- Notifications: pass `notify` the English `message` plus a literal `key=` and `params=`.
- `_()` at import time returns the English source; module-level messages are passed through `_()` again when used.
- The completeness test finds keys by regex, so a key cannot contain `'` or `"`.

### Time

Datetimes are written as aware UTC but SQLite returns them naive. Use naive UTC when subtracting from loaded values (see the `_naive_utc_now` helpers). `app/durations.py` defines resolution time for the ticket page, dashboard and reports: a reopened ticket keeps its old `resolved_at` but does not count as resolved.

### Reports (`app/reports/`)

`stats.py` aggregates in Python over the same filtered ticket list the page shows, so the figures always match the table.

### Frontend

Server-rendered Jinja; `app/static/js/app.js` is progressive enhancement and pages must work without it. It is driven by data attributes (`data-confirm`, `data-autosubmit`, `data-draft`, `data-relative`). Reuse the macros in `app/templates/macros/` for fields, badges, avatars, timestamps, ticket lists and paging.

Phones come first: write base CSS for 375px and add `min-width` queries for wider screens. Below 992px the main links live in the bottom `.tabbar` (`base.html`), not the navbar. To fold secondary content below 768px, use `.sm-fold` / `.sm-extra` with the `fold_button` macro; it stays visible without JS, on wide screens and in print.

The service worker (`app/templates/sw.js`, served at `/sw.js`) only shows an embedded offline page. It must not cache pages: tickets would stay on the device after sign-out.

The navbar presence list is rendered twice, in `base.html` and by `refreshPresence` in `app.js`; change both.

## Migrations

- `migrations/env.py` turns `foreign_keys` off for the migration connection, since batch mode drops and recreates parent tables.
- SQLite DDL is not transactional: batch migrations that may be retried start with `DROP TABLE IF EXISTS _alembic_tmp_<table>`.
- `tests/test_migrations.py` asserts the head revision id; update it with each new migration.

## Tests

- The schema comes from `db.create_all()`, not migrations; only `test_migrations.py` runs those. A model change without a migration can still pass the rest of the suite.
- Do not wrap test-client requests in an app context: Flask would reuse it and share `g`, the session and the logged-in user between requests. `user_factory` and `ticket_factory` return detached objects for this reason.
- `user_factory` defaults to `language="en"` while the app defaults to Spanish, so anonymous pages render in Spanish.
