"""PostgreSQL storage for parsed and lowered cards."""
from __future__ import annotations

import os

import psycopg


def connect() -> psycopg.Connection:
    """Connect to DATABASE_URL (or DATABASE_CONNECTION, the name `.env.dev` uses).

    The connection autocommits; writers group their work with `conn.transaction()`.
    """
    url = os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_CONNECTION")
    if not url:
        raise SystemExit("Set DATABASE_URL to a PostgreSQL connection string.")
    return psycopg.connect(url, autocommit=True)
