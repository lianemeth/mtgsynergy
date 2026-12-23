"""Deriving a typical turn from invented commanders."""
import pytest

from forge import Card, parse_script
from lowering import Event, Listener, LoweredCard
from turn import SpellRange, TypicalTurn

POOL = [Card("a", "1 U", ["Instant"]), Card("b", "1 U", ["Instant"]), Card("c", "3", ["Artifact"]),
        Card("d", "5 G", ["Creature", "Beast"]), Card("e", "", ["Land"])]
EFFECTS = """SVar:Drain:DB$ LoseLife | Defined$ Player.Opponent | LifeAmount$ 2
SVar:Gain:DB$ GainLife | Defined$ You | LifeAmount$ 1
SVar:Draw:DB$ Draw | NumCards$ 1
SVar:Lost:PlayerCountPlayers$HighestLifeLostThisTurn
"""


def turn_of(*triggers, pool=POOL):
    lines = ["Name:Commander", "Types:Legendary Creature", *(f"T:{trigger}" for trigger in triggers)]
    seed = LoweredCard.from_card(parse_script("\n".join(lines) + "\n" + EFFECTS))
    return TypicalTurn.of(seed, pool)


def cast_listener(card_filter, who=None):
    return Listener(Card("Other"), "SpellCast", "Cast", who, card_filter)


@pytest.mark.parametrize("card_filter, name", [
    ("Card", "Instant, MV 2"), ("Card.nonCreature+cmcGE3", "Artifact, MV 3"),
    ("Creature", "Creature Beast, MV 6"), ("Card.wasCastFromExile", "Instant, MV 2")])
def test_most_common_spell_passing_the_filter(card_filter, name):
    assert SpellRange.of(cast_listener(card_filter), POOL).most_common().name == f"(typical spell: {name})"


def test_equally_common_spells_are_chosen_regardless_of_pool_order():
    first = SpellRange.of(cast_listener("Card.cmcGE3"), POOL).most_common()
    assert SpellRange.of(cast_listener("Card.cmcGE3"), POOL[::-1]).most_common() == first


def test_no_spell_passes():
    spells = SpellRange.of(cast_listener("Planeswalker"), POOL)
    assert spells.most_common() is None
    assert spells.share_triggering(cast_listener("Card")) == 0


def test_share_respects_the_caster():
    spells = SpellRange.of(cast_listener("Card", who="opp"), POOL)
    assert spells.share_triggering(cast_listener("Instant")) == 0.5
    assert spells.share_triggering(cast_listener("Instant", who="you")) == 0


def test_cast_trigger_gets_a_spell_it_accepts():
    turn = turn_of("Mode$ SpellCast | ValidCard$ Creature | Execute$ Draw")
    assert [event.card.mv for event in turn.openers] == [6]
    assert turn.play().fired[0] == 1


def test_a_commanders_own_cast_trigger_is_not_part_of_every_turn():
    turn = turn_of("Mode$ SpellCast | ValidCard$ Card.Self | Execute$ Draw")
    assert (turn.openers, turn.assumed) == ([], [])


@pytest.mark.parametrize("trigger", [
    "Mode$ LifeGained | ValidPlayer$ You | Execute$ Draw",
    "Mode$ LifeLost | ValidPlayer$ Opponent | Execute$ Draw",
    "Mode$ Discarded | ValidPlayer$ Player | Execute$ Draw",
    "Mode$ Connives | Execute$ Draw",
    "Mode$ TokenCreated | Execute$ Draw",
    "Mode$ CounterAdded | ValidCard$ Card.Self | CounterType$ P1P1 | Execute$ Draw",
    "Mode$ DamageDone | ValidTarget$ Opponent | ValidSource$ Card.Red | Execute$ Draw"])
def test_every_kind_of_listener_goes_off_once(trigger):
    turn = turn_of(trigger)
    assert len(turn.openers) == 1
    assert turn.play().fired[0] == 1


@pytest.mark.parametrize("trigger", [
    "Mode$ Attacks | ValidCard$ Card.Self | Execute$ Draw",
    "Mode$ DamageDone | ValidTarget$ Player | CombatDamage$ True | Execute$ Draw",
    "Mode$ DamageDone | ValidSource$ Card.Self | ValidTarget$ Player | Execute$ Draw"])
def test_effects_are_assumed_when_the_cause_is_not_modelled(trigger):
    turn = turn_of(trigger)
    assert turn.openers == []
    assert turn.assumed == [Event("Draw")]


@pytest.mark.parametrize("trigger", [
    "Mode$ ChangesZone | ValidCard$ Card.Self | Destination$ Battlefield | Execute$ Draw",
    "Mode$ Attacks | TriggerZones$ Graveyard | Execute$ Draw",
    "Mode$ Phase | Phase$ Upkeep | TriggerZones$ Command | Execute$ Draw"])
def test_triggers_that_do_not_happen_every_turn_on_the_battlefield(trigger):
    assert turn_of(trigger).play().produced == []


def test_no_opener_for_a_trigger_the_seed_sets_off_itself():
    turn = turn_of("Mode$ LifeGained | ValidPlayer$ You | Execute$ Draw",
                   "Mode$ Phase | Phase$ Upkeep | TriggerZones$ Battlefield,Command | Execute$ Gain")
    assert turn.openers == []
    assert turn.play().fired[0] == 1


@pytest.mark.parametrize("threshold, repeats", [(2, None), (3, 2), (4, 2), (5, 3)])
def test_busier_turn_follows_the_commanders_own_threshold(threshold, repeats):
    turn = turn_of("Mode$ SpellCast | ValidCard$ Card | Execute$ Drain",
                   f"Mode$ Phase | Phase$ End of Turn | CheckSVar$ Lost | SVarCompare$ GE{threshold} | Execute$ Draw")
    variants = turn.variants()
    assert variants[0] is turn
    if repeats is None:
        assert len(variants) == 1
    else:
        assert len(variants[1].openers) == repeats
    assert variants[-1].play().fired[1] == 1


def test_no_busier_turn_when_repeating_cannot_help():
    turn = turn_of("Mode$ SpellCast | ValidCard$ Card | Execute$ Gain",
                   "Mode$ Phase | Phase$ End of Turn | CheckSVar$ Lost | SVarCompare$ GE4 | Execute$ Draw")
    assert turn.variants() == [turn]


def test_commander_without_triggers():
    turn = turn_of()
    assert turn.play().produced == []
    assert str(turn) == "nothing"
