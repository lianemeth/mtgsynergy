"""Importing and reading back a small repository of invented cards."""
import pytest

pytest.importorskip("sqlalchemy")

from sqlalchemy import func, select

from db.filters import CardFilter
from db.forge_clone import ForgeClone
from db.importer import Importer
from db.models import CardRecord, EventRecord, ListenerRecord, ModifierRecord, Snapshot, UseRecord
from dataset import Dataset


@pytest.fixture
def importer(database, repository):
    return Importer(database, ForgeClone(str(repository.resources)), engine_version="one", batch_size=2)


def stored_rows(database, snapshot_id):
    """Everything stored per card, without generated ids; origins are given as ordinals."""
    generated = {"id", "snapshot_id", "card_id", "via_listener", "via_use"}
    rows = {}
    with database.session() as session:
        for card in session.scalars(select(CardRecord).where(CardRecord.snapshot_id == snapshot_id)):
            content = []
            for model in (ListenerRecord, UseRecord, ModifierRecord, EventRecord):
                for part in session.scalars(select(model).where(model.card_id == card.id)):
                    values = {name: value for name, value in column_values(part).items()
                              if name not in generated}
                    if model is EventRecord:
                        values["origin"] = origin(session, part)
                    content.append(repr((model.__name__, sorted(values.items()))))
            values = {name: value for name, value in column_values(card).items() if name not in generated}
            rows[card.name] = (values, sorted(content))
    return rows


def column_values(record):
    return {column.name: getattr(record, column.name) for column in record.__table__.columns}


def origin(session, event):
    if event.via_listener is not None:
        source = session.get(ListenerRecord, event.via_listener)
    else:
        source = session.get(UseRecord, event.via_use)
    assert source.card_id == event.card_id
    return type(source).__name__, source.ordinal


def changed_cards(before, after):
    return {name for name in before if before[name] != after.get(name)}


def test_import_and_read_back(database, repository, importer):
    result = importer.run()
    assert (result.created, result.parsed, result.reused) == (True, 3, 0)
    assert (result.card_count, result.fully_lowered) == (3, 2)
    files = Dataset.from_files(str(repository.resources), "Test Engine", ["Test Bolt", "Missing"])
    for lowered in [files.seed, *files.pool, *files.named.values()]:
        lowered.card.path = lowered.card.path.removeprefix(importer.clone.cardsfolder + "/")
    with database.session() as session:
        stored = Snapshot.latest(session).dataset("Test Engine", ["Test Bolt", "Missing"])
    assert stored == files


def test_unknown_seed(database, importer):
    importer.run()
    with database.session() as session, pytest.raises(LookupError, match="Missing"):
        Snapshot.latest(session).dataset("Missing")


def test_nothing_changed_keeps_the_snapshot(importer):
    first, second = importer.run(), importer.run()
    assert not second.created
    assert second.snapshot_id == first.snapshot_id


def test_only_the_edited_card_changes(database, repository, importer):
    first = importer.run()
    repository.replace("b/test_bolt.txt", "NumDmg$ 3", "NumDmg$ 4")       # not committed
    second = importer.run()
    assert (second.created, second.parsed, second.reused) == (True, 1, 2)
    before, after = stored_rows(database, first.snapshot_id), stored_rows(database, second.snapshot_id)
    assert changed_cards(before, after) == {"Test Bolt"}
    with database.session() as session:
        bolt = Snapshot.latest(session).named(["Test Bolt"])["Test Bolt"]
    assert bolt.uses[0].events[1].amount == 4


def test_added_and_removed_scripts(database, repository, importer):
    importer.run()
    repository.script("b/test_bolt.txt").unlink()
    repository.write("n/new.txt", "Name:New Card\nTypes:Land\n")
    repository.commit()
    result = importer.run()
    assert (result.parsed, result.reused, result.removed) == (1, 2, 1)
    assert set(stored_rows(database, result.snapshot_id)) == {"Test Engine", "Test Land", "New Card"}


def test_legality_changes_without_parsing(database, repository, importer):
    importer.run()
    repository.set_legal("Test Engine")
    result = importer.run()
    assert (result.created, result.parsed, result.card_count) == (True, 0, 1)


@pytest.mark.parametrize("version, full", [("two", False), ("one", True)])
def test_everything_is_parsed_again(database, importer, version, full):
    first = importer.run()
    second = Importer(database, importer.clone, engine_version=version).run(full=full)
    assert (second.parsed, second.reused) == (3, 0)
    before, after = stored_rows(database, first.snapshot_id), stored_rows(database, second.snapshot_id)
    assert before == after


def test_failed_import_leaves_no_trace(database, repository, importer, monkeypatch):
    first = importer.run()
    repository.replace("b/test_bolt.txt", "NumDmg$ 3", "NumDmg$ 4")

    def fail(self):
        raise RuntimeError("late failure")
    monkeypatch.setattr(Snapshot, "update_counts", fail)
    with pytest.raises(RuntimeError, match="late failure"):
        importer.run()
    with database.session() as session:
        assert session.scalars(select(Snapshot.id)).all() == [first.snapshot_id]
        assert session.scalar(select(func.count()).select_from(CardRecord)) == 3


def test_candidates(database, importer):
    importer.run()
    with database.session() as session:
        snapshot = Snapshot.latest(session)

        def names(identity, source=None):
            card_filter = CardFilter(source) if source else None
            return {lowered.card.name for lowered in snapshot.candidates(identity, card_filter)}
        assert names("") == {"Test Land"}
        assert names("R") == {"Test Bolt", "Test Land"}
        assert names("WBGR") == {"Test Bolt", "Test Engine", "Test Land"}
        assert names("WBGR", "Card.nonLand+cmcLE3") == {"Test Bolt"}
        assert names("WBGR", "Card.Self") == set()          # only Python can check this one
