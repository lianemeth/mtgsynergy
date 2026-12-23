import pytest

pytest.importorskip("sqlalchemy")

from db.database import DRIVER, Database

URL = "postgresql://user:secret@example.invalid/{}"


@pytest.fixture(autouse=True)
def empty_environment(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_CONNECTION", raising=False)


def test_url_gets_the_installed_driver():
    assert Database(URL.format("cards")).engine.url.drivername == DRIVER


def test_database_url_wins(monkeypatch):
    monkeypatch.setenv("DATABASE_CONNECTION", URL.format("second"))
    assert Database.from_environment().engine.url.database == "second"
    monkeypatch.setenv("DATABASE_URL", URL.format("first"))
    assert Database.from_environment().engine.url.database == "first"


def test_missing_configuration():
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        Database.from_environment()
