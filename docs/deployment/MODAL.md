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
web service starts:

```powershell
modal run modal_app.py::migrate
```

Review migration output and back up/verify the volume before applying upgrades.
`alembic upgrade head` is forward-only and must be run deliberately.

## Local development

The existing local commands remain unchanged. To exercise the Modal image and
ASGI wrapper before deployment, use:

```powershell
modal serve modal_app.py
```

Modal will print a temporary HTTPS URL. Configure a test Secret if the routes
need database/provider credentials; do not put credentials in this file.
