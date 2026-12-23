"""Real resources. Every database is a temporary schema, so existing snapshots are left alone."""
import os
import uuid
from contextlib import contextmanager

import pytest


@pytest.fixture(scope="session")
def forge_res():
    path = os.environ.get("FORGE_RES")
    if not path:
        pytest.skip("FORGE_RES is not set")
    return path


@contextmanager
def temporary_database():
    pytest.importorskip("sqlalchemy")
    from sqlalchemy import text

    from db.database import URL_VARIABLES, Database
    if not any(os.environ.get(variable) for variable in URL_VARIABLES):
        pytest.skip("DATABASE_URL is not set")

    schema = f"test_{uuid.uuid4().hex}"
    server = Database.from_environment()
    with server.engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    database = Database.from_environment(connect_args={"options": f"-csearch_path={schema}"})
    try:
        yield database
    finally:
        database.engine.dispose()
        with server.engine.begin() as connection:
            connection.execute(text("SET LOCAL client_min_messages = warning"))
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        server.engine.dispose()


@pytest.fixture
def empty_database():
    with temporary_database() as database:
        yield database


@pytest.fixture
def database(empty_database):
    empty_database.migrate()
    return empty_database


@pytest.fixture(scope="session")
def full_database(forge_res):
    """A database holding the whole Forge clone."""
    with temporary_database() as database:
        from db.forge_clone import ForgeClone
        from db.importer import Importer
        database.migrate()
        Importer(database, ForgeClone(forge_res)).run()
        yield database
