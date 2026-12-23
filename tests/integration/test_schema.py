"""The SQL migrations and the mapped classes describe the same tables."""
import pytest

pytest.importorskip("sqlalchemy")

from sqlalchemy import inspect
from sqlalchemy.exc import ProgrammingError

from db.models import Base, Snapshot, SnapshotNotFound


def test_models_match_the_migrations(database):
    dialect = database.engine.dialect
    inspector = inspect(database.engine)
    assert set(inspector.get_table_names()) == set(Base.metadata.tables) | {"schema_migrations"}
    for name, table in Base.metadata.tables.items():
        actual = {}
        for column in inspector.get_columns(name):
            type_name = column["type"].compile(dialect).replace("BIGINT", "INTEGER")
            actual[column["name"]] = (type_name, column["nullable"])
        declared = {}
        for column in table.columns:
            declared[column.name] = (column.type.compile(dialect), column.nullable)
        assert declared == actual, name
        assert inspector.get_pk_constraint(name)["constrained_columns"] == ["id"]
        actual_keys = {key["constrained_columns"][0]: key["referred_table"]
                       for key in inspector.get_foreign_keys(name)}
        declared_keys = {key.parent.name: key.column.table.name for key in table.foreign_keys}
        assert declared_keys == actual_keys, name


def test_migrations_run_once_and_in_order(empty_database, tmp_path):
    (tmp_path / "002_b.sql").write_text("INSERT INTO numbers VALUES (2); INSERT INTO numbers VALUES (3);")
    (tmp_path / "001_a.sql").write_text("CREATE TABLE numbers (n int); -- 100% plain SQL")
    assert empty_database.migrate(tmp_path) == ["001_a.sql", "002_b.sql"]
    assert empty_database.migrate(tmp_path) == []


def test_failed_migration_applies_nothing(empty_database, tmp_path):
    (tmp_path / "001_a.sql").write_text("CREATE TABLE numbers (n int);")
    (tmp_path / "002_b.sql").write_text("INSERT INTO missing VALUES (1);")
    with pytest.raises(ProgrammingError):
        empty_database.migrate(tmp_path)
    assert inspect(empty_database.engine).get_table_names() == []


@pytest.mark.parametrize("migrated", [False, True])
def test_no_snapshot_yet(empty_database, migrated):
    if migrated:
        empty_database.migrate()
    with empty_database.session() as session, pytest.raises(SnapshotNotFound):
        Snapshot.latest(session)
