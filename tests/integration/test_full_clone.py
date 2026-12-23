"""The database against the files, over every real card."""
import re
from pathlib import Path

import pytest

pytest.importorskip("sqlalchemy")

from sqlalchemy import func, select

from dataset import Dataset
from db.filters import CardFilter
from db.models import CardRecord, ListenerRecord, Snapshot
from forge import COLOR_LETTERS, load_cards


@pytest.fixture
def session(full_database):
    with full_database.session() as session:
        yield session


@pytest.mark.parametrize("identity_size", [0, len(COLOR_LETTERS)], ids=["colourless", "five colours"])
def test_both_sources_give_the_same_dataset(session, forge_res, identity_size):
    """Equal input in equal order means equal rankings and loops. Five colours covers every card."""
    snapshot = Snapshot.latest(session)
    seed_name = session.scalar(
        select(CardRecord.name).join(ListenerRecord)
        .where(CardRecord.is_commander, CardRecord.is_legal_deck_card(),
               func.cardinality(CardRecord.color_identity) == identity_size)
        .group_by(CardRecord.id).order_by(func.count().desc(), CardRecord.name).limit(1))
    files = Dataset.from_files(forge_res, seed_name)
    stored = snapshot.dataset(seed_name)

    cardsfolder = forge_res + "/cardsfolder/"
    for lowered in [files.seed, *files.pool]:
        lowered.card.path = lowered.card.path.removeprefix(cardsfolder)
    assert stored.seed == files.seed
    assert [lowered.card.name for lowered in stored.pool] == [lowered.card.name for lowered in files.pool]
    different = []
    for from_database, from_files in zip(stored.pool, files.pool):
        if from_database != from_files:
            different.append(from_files.card.name)
    assert not different
    assert stored.coverage == files.coverage
    assert list(stored.coverage.unknown) == list(files.coverage.unknown)    # decides printed ties


def test_filter_condition_never_drops_a_matching_card(session, forge_res):
    sources = set()
    for path in Path(forge_res, "cardsfolder").rglob("*.txt"):
        script = path.read_text(encoding="utf-8", errors="replace")
        for source in re.findall(r"ValidCard\$([^|\n]+)", script):
            sources.add(source.strip())
    assert sources

    # Filters only read types, mana value and colours: one card per combination is enough.
    query = (select(func.min(CardRecord.name))
             .where(CardRecord.snapshot_id == Snapshot.latest(session).id)
             .group_by(CardRecord.types, CardRecord.mv, CardRecord.colors))
    cards = load_cards(forge_res + "/cardsfolder")
    sample = [cards[name] for name in session.scalars(query)]

    accepted = {}
    for source in sources:
        card_filter = CardFilter(source)
        condition = card_filter.condition(CardRecord)
        if condition is None:
            continue
        sql = card_filter.sql(CardRecord)
        if sql not in accepted:
            accepted[sql] = set(session.scalars(query.where(condition)))
        for card in sample:
            if card.name not in accepted[sql]:
                assert not card_filter.matches(card), f"{source} -> {sql} drops {card.name}"
    assert accepted
