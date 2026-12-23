"""Command line entry point for the schema migrations.

usage: python -m db.migrate
"""
from __future__ import annotations

from db.database import Database


def main() -> None:
    applied = Database.from_environment().migrate()
    if applied:
        print("Applied:", ", ".join(applied))
    else:
        print("Already up to date")


if __name__ == "__main__":
    main()
