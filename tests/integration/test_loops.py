"""Loop detection regression tests on real cards."""
import pytest

import engine
from forge import load_cards
from lowering import Event, LoweredCard, lower_listener
from turn import TypicalTurn

SEED = "Y'shtola, Night's Blessed"


@pytest.fixture(scope="module")
def cards(forge_res):
    return load_cards(forge_res + "/cardsfolder")


def listeners(cards, *names):
    return [l for n in names for t in cards[n].triggers if (l := lower_listener(cards[n], t))]


def play(cards, *names):
    turn = TypicalTurn.of(LoweredCard.from_card(cards[SEED]), cards.values())
    return turn.play(listeners(cards, *names))


@pytest.mark.parametrize("pair", [("Vito, Thorn of the Dusk Rose", "Exquisite Blood"),
                                  ("Sanguine Bond", "Exquisite Blood")])
def test_drain_loops_are_infinite_and_win(cards, pair):
    sc = play(cards, *pair)
    assert sc.loop is not None and sc.loop.kind == "infinite"
    assert "opponents lose the game" in sc.loop.outcome
    assert sc.fired[0] == 1                     # Y'shtola's end-step draw: condition met


def test_same_direction_cards_do_not_loop(cards):
    # both turn "you gain life" into "opponent loses life": nothing closes the cycle
    assert play(cards, "Vito, Thorn of the Dusk Rose", "Sanguine Bond").loop is None


def test_payment_each_cycle_is_bounded(cards):
    sc = play(cards, "Oloro, Ageless Ascetic", "Exquisite Blood")
    assert sc.loop is not None and sc.loop.kind == "bounded"


def test_counter_types_must_match(cards):
    # Rosie puts +1/+1 counters; Nest of Scarabs wants -1/-1 counters
    seed = cards[SEED]
    ls = listeners(cards, "Rosie Cotton of South Lane", "Nest of Scarabs")
    sc = engine.run(seed, ls, [Event("Token", "you", 1)])
    assert sc.loop is None


def test_once_per_turn_triggers_cannot_loop(cards):
    # "your second card each turn" fires once, so it can't sustain a loop
    lst = listeners(cards, "Princess Irulan Corrino")
    assert any(l.limit == 1 for l in lst)
