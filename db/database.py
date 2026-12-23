"""Connection handling: the engine, its sessions and the schema migrations."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, create_engine, func, make_url, select, text
from sqlalchemy.orm import Session

URL_VARIABLES = ("DATABASE_URL", "DATABASE_CONNECTION")     # the first one set wins
DRIVER = "postgresql+psycopg"
MIGRATIONS = Path(__file__).parent / "migrations"


class Database:
    """One PostgreSQL database. Sessions commit nothing on their own: writers use `session.begin()`."""

    def __init__(self, url: str, **engine_options: Any) -> None:
        # plain postgresql:// URLs would select psycopg 2
        self.engine = create_engine(make_url(url).set(drivername=DRIVER), **engine_options)

    @classmethod
    def from_environment(cls, **engine_options: Any) -> Database:
        for variable in URL_VARIABLES:
            url = os.environ.get(variable)
            if url:
                return cls(url, **engine_options)
        raise RuntimeError(f"Set {URL_VARIABLES[0]} to a PostgreSQL connection string.")

    def session(self) -> Session:
        return Session(self.engine)

    @staticmethod
    def lock(connection: Connection | Session, name: str) -> None:
        """Hold a named lock until the transaction ends, so two processes never do the same job.

        Advisory locks span the whole database; the schema name keeps separate schemas independent.
        """
        key = func.hashtext(func.concat(func.current_schema(), ".", name))
        connection.execute(select(func.pg_advisory_xact_lock(key)))

    def migrate(self, directory: Path = MIGRATIONS) -> list[str]:
        """Apply the SQL files not applied yet, in name order and one transaction; return their names."""
        applied: list[str] = []
        with self.engine.begin() as connection:
            self.lock(connection, "migrate")
            connection.execute(text("SET LOCAL client_min_messages = warning"))
            connection.execute(text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"))
            done = set(connection.scalars(text("SELECT name FROM schema_migrations")))
            for path in sorted(directory.glob("*.sql")):
                if path.name in done:
                    continue
                # a file holds several statements, which only parameterless execution allows
                connection.exec_driver_sql(path.read_text(encoding="utf-8"),
                                           execution_options={"no_parameters": True})
                connection.execute(text("INSERT INTO schema_migrations (name) VALUES (:name)"),
                                   {"name": path.name})
                applied.append(path.name)
        return applied
