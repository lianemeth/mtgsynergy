import pytest

from forge import Card


@pytest.mark.parametrize("types, expected", [
    (["Legendary", "Creature"], True), (["Plane", "Dominaria"], False), (["Scheme"], False)])
def test_is_deck_card(types, expected):
    assert Card("Some Card", types=types).is_deck_card is expected


def test_is_rebalanced():
    assert Card("A-Some Card").is_rebalanced
    assert not Card("A Some Card").is_rebalanced
