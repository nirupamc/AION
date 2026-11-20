# AION backend deployment on Modal

The deployed ASGI entrypoint is `modal_app.py:fastapi_app`, which imports the
existing FastAPI object as `app.main:app` after adding `apps/api` to
`PYTHONPATH`. No routes or music-intelligence code are duplicated.

## Modal resources

- App: `aion-api`
- Secret: `aion-production`
- Volume: `aion-data`, mounted at `/data`
- Production SQLite URL: `sqlite:////data/aion.db`

## Setup and deployment commands

Run these from the repository root. The commands create resources only; they
do not deploy the app automatically.

```powershell
python -m pip install modal
modal setup
modal environment create production
modal volume create --env production aion-data
```

Create the Secret in the Modal dashboard, or use the CLI with placeholders (do
not paste credentials into source control or chat):

```powershell
modal secret create --env production aion-production `
  ENV=production LOG_LEVEL=INFO DATABASE_URL=sqlite:////data/aion.db `
  FRONTEND_URL=https://<your-vercel-domain> `
  SPOTIFY_CLIENT_ID=<value> SPOTIFY_CLIENT_SECRET=<value> `
  SPOTIFY_REDIRECT_URI=https://<modal-host>/auth/spotify/callback `
  SPOTIFY_SCOPES="user-read-private user-read-email user-library-read playlist-read-private playlist-read-collaborative playlist-modify-private playlist-modify-public" `
  OAUTH_STATE_SECRET=<long-random-value> `
  SOUNDCHARTS_CLIENT_ID=<value> SOUNDCHARTS_CLIENT_SECRET=<value> `
  GETSONGBPM_API_KEY=<value>
```

Add optional provider base URLs and tuning variables from the list below when
overriding their defaults. Use `--force` only when intentionally replacing an
existing Secret. `modal serve` is the ephemeral development endpoint; deploy
to the production environment only after the local checks pass:

```powershell
modal serve modal_app.py
modal run --env production modal_app.py::migrate
modal deploy --env production modal_app.py
```

`modal deploy` prints the stable HTTPS web URL for `fastapi_app`; record it as
the Modal backend URL and use it for `SPOTIFY_REDIRECT_URI` and Vercel.

The local `data/` database is not uploaded or included in the image. If a
database snapshot is needed later, upload it explicitly with the Modal CLI
after stopping writes and validating the file, for example:

```powershell
modal volume put aion-data .\data\aion.db /aion.db
```

Then set `DATABASE_URL=sqlite:////data/aion.db` in the Secret (the volume file
must be placed at `/data/aion.db`; use a temporary staging path or rename in a
one-off maintenance function if required). Never commit the database file.

## Required Secret variables

Set these names in `aion-production`; do not hardcode values in source:

```text
ENV
LOG_LEVEL
DATABASE_URL
FRONTEND_URL
SPOTIFY_CLIENT_ID
SPOTIFY_CLIENT_SECRET
SPOTIFY_REDIRECT_URI
SPOTIFY_SCOPES
OAUTH_STATE_SECRET
SOUNDCHARTS_CLIENT_ID
SOUNDCHARTS_CLIENT_SECRET
SOUNDCHARTS_BASE_URL
SOUNDCHARTS_TOKEN_URL
GETSONGBPM_API_KEY
GETSONGBPM_BASE_URL
GETSONGBPM_MIN_INTERVAL
GETSONGBPM_ANALYSIS_VERSION
GETSONGBPM_ATTRIBUTION_URL
MUSICBRAINZ_BASE_URL
MUSICBRAINZ_USER_AGENT
MUSICBRAINZ_MIN_INTERVAL
SOUNDCHARTS_ANALYSIS_VERSION
```

`SPOTIFY_REDIRECT_URI` must be set after Modal returns its HTTPS hostname:

```text
https://<MODAL-BACKEND-HOST>/auth/spotify/callback
```

Add that exact URL to the Spotify Developer Dashboard.

## Safe migration procedure

Migrations are exposed as an explicit Modal function and are not run when the
web service starts. `migrate()` performs these checks itself and aborts before
committing the volume if any of them fails:

1. Reload the `aion-data` volume.
2. Require the target to be exactly `/data/aion.db` and the configured
   `DATABASE_URL` to be `sqlite:////data/aion.db`.
3. Require the database file to exist.
4. Require `PRAGMA integrity_check` to return `ok`.
5. Require the database's `alembic_version` to be exactly `0004_saved_flows`.
6. Write a timestamped backup under `/data` using SQLite's online backup API
   and integrity-check the backup.
7. Run `alembic upgrade head` against that exact file.
8. Require the applied revision to be `0005_manual_playlist_drafts`, the three
   new `playlist_draft*` tables and the existing `saved_flows`/
   `saved_flow_tracks`/`flow_exports` tables to be present.
9. Require `PRAGMA wal_checkpoint(TRUNCATE)` to complete without reporting
   `busy`.
10. Commit the volume only after every check passes.

**Operator precondition:** `max_containers=1` limits only the migration
function. It does not stop the API function from writing to the same SQLite
file on the shared volume, and SQLite pragmas are not a distributed lock.
Before migrating you must:

1. Stop the API deployment (or scale it to zero) and confirm no API containers
   are running.
2. Confirm no other function or process is writing to `aion-data`.
3. Run the migration explicitly:

```powershell
modal run --env production modal_app.py::migrate
```

4. Restart the API only after the migration reports success. If it aborts, the
   volume is left untouched (apart from the verified backup file) and the
   reported check must be resolved before retrying.

`alembic upgrade head` is forward-only and must be run deliberately.

## Safe enrichment procedure

Enrichment is exposed as an explicit Modal function (`enrich`) and is not run
when the web service starts. It uses the repaired Phase 1 runner and processes
a bounded batch against the production SQLite database on the `aion-data`
volume.

Required argument:

- `source`: enrichment provider name. Supported values are `soundcharts` and
  `getsongbpm`. There is no default provider.

Optional arguments:

- `limit`: batch size, default `25`, maximum `500`.
- `force`: re-query tracks already enriched for the selected source/version.

Invocation:

```powershell
modal run --env production modal_app.py::enrich --source soundcharts
modal run --env production modal_app.py::enrich --source soundcharts --limit 25
modal run --env production modal_app.py::enrich --source getsongbpm --limit 100 --force
```

Operational precondition (single writer):

`max_containers=1` limits only the `enrich` function. It does not stop the API
function or any other writer from touching the same SQLite file. Before
enriching you must:

1. Stop the API deployment (or scale it to zero) and confirm no API containers
   are running.
2. Confirm no migration or other database writer is active.
3. Run enrichment as a controlled maintenance operation; do not schedule
   overlapping enrichment jobs.
4. Restart the API only after enrichment has completed and the volume commit
   has succeeded.

Expected success behavior:

1. The `aion-data` volume is reloaded.
2. The runner validates source and limit, selects candidates, and queries the
   provider.
3. SQLite WAL checkpointing runs after database work.
4. The SQLAlchemy engine is disposed.
5. The volume is committed.
6. A structured summary is returned, including `volume_committed: true`.

Expected failure behavior:

- If the runner fails after some per-track commits, checkpoint, engine
  disposal, and volume commit are still attempted so completed work is not
  discarded; the original runner exception is then re-raised.
- If WAL checkpointing fails, the failure is reported clearly.
- If engine disposal fails, the failure is reported clearly.
- If `volume.commit()` fails, a `RuntimeError` containing "Volume commit
  failed" is raised and success is not reported.
- Cleanup is attempted exactly once.

Verification without exposing secrets:

- Confirm the command returns a summary with `status` and
  `volume_committed: true`.
- Re-run with a small `limit` and inspect aggregate counts only; do not print
  credentials or raw provider payloads.
- Restart the API and verify enrichment status endpoints reflect the updated
  counts.

## Local development

The existing local commands remain unchanged. To exercise the Modal image and
ASGI wrapper before deployment, use:

```powershell
modal serve modal_app.py
```

Modal will print a temporary HTTPS URL. Configure a test Secret if the routes
need database/provider credentials; do not put credentials in this file.
