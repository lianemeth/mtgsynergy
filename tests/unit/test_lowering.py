from dataclasses import fields

import pytest

from forge import Card
from lowering import INHERITED_AMOUNT, Event, collect_unknown, lower_listener


def test_event_json_has_every_field():
    names = {field.name for field in fields(Event)} - {"card"} | {"card_name"}
    assert set(Event("Draw").to_json()) == names


def test_event_survives_json_and_gets_the_given_card_object():
    card = Card("Some Card")
    event = Event("PutCounter", "opp", INHERITED_AMOUNT, True, card, "on self", 0.6, "P1P1")
    restored = Event.from_json(event.to_json(), {card.name: card})
    assert restored == event
    assert restored.card is card


def test_event_without_card():
    assert Event.from_json(Event("Draw").to_json(), {}) == Event("Draw")


def test_event_with_an_unavailable_card_is_an_error():
    with pytest.raises(KeyError):
        Event.from_json(Event("Cast", card=Card("Some Card")).to_json(), {})


def test_unknown_nodes_are_collected_per_block():
    card = Card("Some Card")
    with collect_unknown() as first:
        lower_listener(card, {"Mode": "One"})
    with collect_unknown() as second:
        lower_listener(card, {"Mode": "Two"})
        lower_listener(card, {"Mode": "Two"})
    lower_listener(card, {"Mode": "Outside"})
    assert first == ["T:One"]
    assert second == ["T:Two", "T:Two"]


def test_lowered_card_keeps_trigger_indexes(engine_card):
    assert list(engine_card.listeners_at) == [0, 2]      # trigger 1 is not understood
    assert engine_card.unknown == ["T:NoSuchMode"]
    assert not engine_card.is_fully_lowered


def test_fully_lowered_card(spell):
    assert spell.is_fully_lowered
    assert [event.kind for event in spell.uses[0].events] == ["Cast", "Damage"]
