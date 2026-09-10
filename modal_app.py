"""Modal deployment wrapper for the existing AION FastAPI application.

This file intentionally defines no API routes. It packages and serves the
existing ``apps/api/app/main.py`` application through Modal's ASGI support.
Production configuration is supplied by the ``aion-production`` Modal Secret.
"""

from __future__ import annotations

import subprocess
import sys

import modal


APP_DIR = "/root/apps/api"

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install_from_pyproject("apps/api/pyproject.toml")
    .add_local_dir("apps/api", remote_path=APP_DIR, copy=True)
)

app = modal.App("aion-api")
data_volume = modal.Volume.from_name("aion-data", create_if_missing=True)
production_secret = modal.Secret.from_name("aion-production")


@app.function(
    image=image,
    secrets=[production_secret],
    volumes={"/data": data_volume},
    # SQLite is retained for this deployment; keep a single API container to
    # avoid concurrent writers across containers sharing the Volume.
    max_containers=1,
    timeout=120,
)
@modal.asgi_app()
def fastapi_app():
    """Return the existing FastAPI application (import path: app.main:app)."""
    sys.path.insert(0, APP_DIR)
    from app.main import app as application

    return application


@app.function(
    image=image,
    secrets=[production_secret],
    volumes={"/data": data_volume},
    timeout=300,
)
def migrate() -> None:
    """Explicitly apply Alembic migrations; never runs during API startup."""
    subprocess.run(
        ["alembic", "upgrade", "head"],
        cwd=APP_DIR,
        check=True,
    )
