import pytest

pytest.importorskip("sqlalchemy")

import db.importer
from db.forge_clone import Script
from db.importer import Importer, ImportPlan, ParsedCard
from db.models import CardPlacement, StoredCard
from forge import Card

STORED = StoredCard(1, "Some Card", Script("s/some.txt", "abc"), position=4, in_legal_pool=True)
PARSED = ParsedCard(Card("Other Card"), Script("o/other.txt", "def"))


@pytest.mark.parametrize("plan, expected", [
    (ImportPlan([], [(STORED, CardPlacement(4, True))], 0), True),
    (ImportPlan([], [(STORED, CardPlacement(5, True))], 0), False),
    (ImportPlan([], [(STORED, CardPlacement(4, False))], 0), False),
    (ImportPlan([], [(STORED, CardPlacement(4, True))], 1), False),
    (ImportPlan([(PARSED, CardPlacement(5, True))], [(STORED, CardPlacement(4, True))], 0), False)],
    ids=["same", "moved", "legality", "removed", "parsed"])
def test_plan_changes_nothing(plan, expected):
    assert plan.changes_nothing is expected


def test_engine_version_follows_the_code(tmp_path, monkeypatch):
    for name in ("forge.py", "lowering.py", "engine.py"):
        (tmp_path / name).write_text("a = 1\n")
    monkeypatch.setattr(db.importer, "ROOT", tmp_path)
    version = Importer.current_engine_version()
    (tmp_path / "engine.py").write_text("a = 2\n")            # scoring doesn't shape the rows
    assert Importer.current_engine_version() == version
    (tmp_path / "forge.py").write_bytes(b"a = 1\r\n")         # nor do line endings
    assert Importer.current_engine_version() == version
    (tmp_path / "lowering.py").write_text("a = 2\n")
    assert Importer.current_engine_version() != version
