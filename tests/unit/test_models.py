"""Conversions between records and domain objects; no database involved."""
import pytest

pytest.importorskip("sqlalchemy")

from db.forge_clone import Script
from db.models import CardPlacement, CardRecord, EventRecord, ListenerRecord, ModifierRecord, UseRecord
from forge import Card
from lowering import INHERITED_AMOUNT, Event, Listener, Modifier

SCRIPT = Script("t/test.txt", "abc")
PLACEMENT = CardPlacement(7, True)


@pytest.fixture
def record(engine_card):
    return CardRecord.from_lowered(engine_card, SCRIPT, PLACEMENT)


def test_card_columns(record):
    assert (record.name, record.mana_cost, record.mv) == ("Test Engine", "2 W B", 4)
    assert (record.colors, record.color_identity) == (["B", "W"], ["B", "G", "W"])
    assert (record.types, record.subtypes) == (["Legendary", "Creature"], ["Human", "Wizard"])
    assert record.is_commander and record.in_legal_pool and record.position == 7
    assert (record.script_path, record.script_sha) == (SCRIPT.path, SCRIPT.sha)
    assert record.unknown_nodes == ["T:NoSuchMode"]


def test_only_legendary_creatures_are_commanders(spell):
    assert not CardRecord.from_lowered(spell, SCRIPT, PLACEMENT).is_commander


@pytest.mark.parametrize("name", ["spell", "engine_card"])
def test_card_round_trip(name, request):
    lowered = request.getfixturevalue(name)
    lowered.card.path = SCRIPT.path
    assert CardRecord.from_lowered(lowered, SCRIPT, PLACEMENT).to_lowered() == lowered


def test_rebuilt_parts_share_one_card_object(record):
    lowered = record.to_lowered()
    parts = [*lowered.listeners, *lowered.uses, *lowered.modifiers]
    assert len(parts) > 3
    for part in parts:
        assert part.card is lowered.card


@pytest.mark.parametrize("types, expected", [
    (["Legendary", "Creature", "Cat"], (["Legendary", "Creature"], ["Cat"])),
    (["Artifact", "Creature", "Golem"], (["Artifact", "Creature"], ["Golem"])),
    (["Land"], (["Land"], [])),
    (["Stickers"], (["Stickers"], [])),
    ([], ([], []))])
def test_split_types(types, expected):
    assert CardRecord.split_types(types) == expected


def test_split_hints():
    assert CardRecord.split_hints("Ability$Token | Type$Elf|") == ["Ability$Token", "Type$Elf"]
    assert CardRecord.split_hints("") == []


def test_listener_columns(engine_card):
    filtered = ListenerRecord.from_listener(engine_card.listeners_at[0], 0)
    assert filtered.filter_src == "Card.nonCreature+cmcGE3"
    assert "cards.mv >= 3" in filtered.filter_sql
    assert filtered.filter_tree == {"any": [{"base": "Card", "all": ["nonCreature", "cmcGE3"]}]}
    assert filtered.condition is None

    conditional = ListenerRecord.from_listener(engine_card.listeners_at[2], 2)
    assert conditional.condition == {"counter": "you_life_gained", "op": ">=", "value": 4}
    assert conditional.optional and conditional.filter_sql is None


def test_listener_round_trip_with_every_field_set():
    card = Card("Some Card")
    listener = Listener(card, "Mode", "PutCounter", "opp", "Creature", "Card.Red", "Upkeep",
                        ("cards_drawn", 2), [Event("Draw", card=card)], "text", True, True, 1, True,
                        True, "P1P1")
    assert ListenerRecord.from_listener(listener, 0).to_listener(card) == listener


def test_use_round_trip(engine_card):
    for ordinal, use in enumerate(engine_card.uses):
        assert UseRecord.from_use(use, ordinal).to_use(engine_card.card) == use


@pytest.mark.parametrize("value", [2, 1.5, "End of Turn", ""])
def test_modifier_round_trip_keeps_the_value_type(value):
    card = Card("Some Card")
    modifier = Modifier(card, "Kind", value, "Card.Red", "text")
    restored = ModifierRecord.from_modifier(modifier, 0).to_modifier(card)
    assert restored == modifier
    assert type(restored.value) is type(value)


def test_inherited_amount_has_no_number():
    assert EventRecord.from_event(Event("Draw", amount=INHERITED_AMOUNT)).amount is None
    assert EventRecord.from_event(Event("Draw", amount=2)).amount == 2


def test_events_name_their_origin(record):
    expected = 0
    for part in record.listeners:
        expected += len(part.effects)
    for part in record.uses:
        expected += len(part.events)
    assert len(record.events) == expected
    for event in record.events:
        assert (event.listener is None) != (event.use is None)
