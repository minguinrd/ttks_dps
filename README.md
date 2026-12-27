# ttks_dps — ticketing webapp

A small Flask helpdesk app: users open support tickets, agents work a shared
queue (claim, assign, resolve, reopen), admins manage users and departments.
SQLite database, in-app notifications only — no email is ever sent.

## Roles

- **user** — open tickets, track and comment on their own tickets
- **agent** — work the queue: claim, release, resolve and reopen tickets
- **admin** — agent powers plus assigning tickets and managing users/departments;
  admins also set the site name, logo, and accent color at **Admin → Branding**
  (logo uploads are stored in `DATA_DIR/branding/`)

## Display language

Spanish is the default: anonymous pages and new accounts render in Spanish,
and existing accounts were switched over by the `spanish default language`
migration. Each user picks English or Spanish on their profile page
(`/profile`); the choice applies to every page from the next request on. New
user-visible strings
must be marked with `_()` and added to `app/locales/es.json` — the
`tests/test_i18n_completeness.py` gate fails the build on any marked string
missing from the catalog, any stale catalog key, or any computed translation
key.

## Local development

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
set -a; . ./.env; set +a   # the flask CLI reads config from the environment
flask db upgrade           # apply migrations
flask seed-admin           # idempotent; creates the ADMIN_* account (must change password on first login)
flask run                  # http://localhost:5000
```

## Verification

```sh
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest -q
```

## Docker

```sh
cp .env.example .env       # set SECRET_KEY and ADMIN_* first
docker compose up --build
```

The app is served by gunicorn on **http://localhost:8000**. Migrations run and
the admin account is seeded on every start (both are idempotent). The SQLite
database and avatar uploads live in the `ttks_data` volume mounted at `/data`;
`docker compose down` keeps that volume.

## Backups

While the app is running it snapshots the SQLite database into
`DATA_DIR/backups/` (the `ttks_data` volume in Docker) once a day at
`BACKUP_HOUR` (`HH:MM`, local time — UTC inside the Docker image; default
`03:00`), keeping the newest
`BACKUP_KEEP` files (default `7`). With several gunicorn workers only one
process (the holder of `DATA_DIR/backups/.scheduler.lock`) takes the backup. Admins can trigger a snapshot and download
backup files from the **Backups** admin page (`/admin/backup`).

**Download those files off the machine — backups living in the same volume as
the live database are not off-box protection.** Copy them to another host,
object storage, or removable media on a regular basis.

To restore a backup (Docker):

```sh
docker compose stop web
docker compose run --rm --entrypoint flask web restore-backup /data/backups/<file>
docker compose start web
```

`flask restore-backup` refuses to restore the live database over itself, runs
`PRAGMA integrity_check` on the backup first, keeps a safety copy of the
current database as `DATA_DIR/pre-restore-<UTCtimestamp>.db` (plus a matching
`-wal` file after an unclean stop; keep the two together), swaps the backup
in, and deletes stale `-wal`/`-shm` sidecar files.

## Environment variables

Pinned in `.env.example` and read by `app/config.py`:

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Flask session/CSRF signing key — set a long random value |
| `DATA_DIR` | Where the SQLite DB and avatars live (default `./data`, `/data` in Docker) |
| `ADMIN_USERNAME` | Initial admin created by `flask seed-admin` |
| `ADMIN_PASSWORD` | Initial admin password (forced change on first login) |
| `BACKUP_HOUR` | Daily backup time as `HH:MM`, local (default `03:00`) |
| `BACKUP_KEEP` | How many backup files to keep in `DATA_DIR/backups` (default `7`) |
| `SESSION_COOKIE_SECURE` | `true` when served over HTTPS (session/remember cookies become Secure; default `false`) |
| `TRUSTED_PROXIES` | Number of reverse proxies whose `X-Forwarded-*` headers are trusted (default `0`; use `1` behind nginx/Traefik so OAuth redirect URLs get `https`) |
| `GUNICORN_WORKERS` | Gunicorn worker count in Docker (default `2`; see `gunicorn.conf.py` for the other `GUNICORN_*` knobs) |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Optional Google sign-in — the "Sign in with Google" button appears only when both are set. Google sign-in creates an active account immediately (no admin approval); password registration still requires approval. An existing account is never matched by email: its owner signs in with their password and connects Google from the profile page. |

The app refuses to start without `SECRET_KEY` or with a malformed
`BACKUP_HOUR`. `GET /healthz` is an unauthenticated health probe (used by the
Docker `HEALTHCHECK`).

`FLASK_APP=wsgi:app` is also set there for the flask CLI (the Docker image sets
it itself).
