"""Apply the SQL files in db/migrations/ in name order, each once.

usage: python -m db.migrate
"""
from __future__ import annotations

from pathlib import Path

import psycopg

from db import connect

MIGRATIONS = Path(__file__).parent / "migrations"
LOCK_KEY = 0x6D7467_01             # one migration run at a time


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply pending migrations in one transaction and return their names."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        conn.execute("SET LOCAL client_min_messages = warning")
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                          name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
        done = {name for (name,) in conn.execute("SELECT name FROM schema_migrations")}
        pending = [p for p in sorted(MIGRATIONS.glob("*.sql")) if p.name not in done]
        for path in pending:
            conn.execute(path.read_bytes())
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
    return [p.name for p in pending]


if __name__ == "__main__":
    with connect() as connection:
        print("Applied:", ", ".join(migrate(connection)) or "nothing, already up to date")
