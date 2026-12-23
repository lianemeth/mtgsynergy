"""The propagator, the loop detector and the links that depend on the seed's typical turn."""
import pytest

from engine import links_fed_by_seed, links_for_modifier, run
from forge import Card
from lowering import END_STEP, INHERITED_AMOUNT, Event, Listener, Modifier
from turn import SpellRange, TypicalTurn

SEED = Card("Seed")
OTHER = Card("Other")
GAIN, DRAW = Event("GainLife", "you", 1), Event("Draw", "you", 1)
DRAIN = Event("LoseLife", "opp", 1)


def waits_for(kind, *effects, card=OTHER, who=None, **options):
    return Listener(card, "Mode", kind, who, effects=list(effects), **options)


def turn_with(*listeners, openers=(), assumed=(), casts=()):
    return TypicalTurn(SEED, list(listeners), list(openers), list(assumed), list(casts))


# --------------------------------------------------------------------------- propagation


def test_steps_fire_only_on_request():
    upkeep = waits_for("Phase", GAIN, card=SEED, phase="Upkeep")
    assert run(SEED, [upkeep], []).fired[0] == 0
    scenario = run(SEED, [upkeep], [], with_steps=True)
    assert scenario.fired[0] == 1
    assert scenario.produced == [GAIN]


@pytest.mark.parametrize("phase", ["Upkeep", END_STEP])
def test_an_extra_phase_repeats_its_own_step_only(phase):
    listener = waits_for("Phase", DRAW, card=SEED, phase=phase)
    same, different = Modifier(OTHER, "ExtraPhase", phase), Modifier(OTHER, "ExtraPhase", "Combat")
    assert run(SEED, [listener], [], [same], with_steps=True).fired[0] == 2
    assert run(SEED, [listener], [], [different], with_steps=True).fired[0] == 1


def test_seed_effects_are_produced_and_outside_events_are_not():
    scenario = run(SEED, [], [DRAW], seed_effects=[GAIN])
    assert scenario.produced == [GAIN]


def test_that_much_without_a_trigger_is_the_smallest_amount():
    scenario = run(SEED, [], [], seed_effects=[Event("GainLife", "you", INHERITED_AMOUNT)])
    assert scenario.produced == [GAIN]


# --------------------------------------------------------------------------- loops


def test_a_chain_that_causes_itself_is_a_loop():
    scenario = run(SEED, [waits_for("GainLife", DRAIN), waits_for("LoseLife", GAIN)], [GAIN])
    assert scenario.loop is not None and scenario.loop.kind == "infinite"
    assert len(scenario.loop.steps) == 2


def test_equal_events_side_by_side_are_not_a_loop():
    scenario = run(SEED, [waits_for("GainLife", DRAIN)], [GAIN] * 10)
    assert scenario.fired[0] == 10
    assert scenario.loop is None


@pytest.mark.parametrize("option, kind", [("optional", "optional"), ("unless_cost", "bounded")])
def test_a_loop_that_can_be_stopped(option, kind):
    listeners = [waits_for("GainLife", DRAIN, **{option: True}), waits_for("LoseLife", GAIN)]
    assert run(SEED, listeners, [GAIN]).loop.kind == kind


def test_a_mandatory_loop_wins_over_an_equally_short_one_with_a_payment():
    paid = waits_for("GainLife", DRAIN, unless_cost=True)
    listeners = [paid, waits_for("GainLife", DRAIN), waits_for("LoseLife", GAIN)]
    assert run(SEED, listeners, [GAIN]).loop.kind == "infinite"


# --------------------------------------------------------------------------- links


def test_candidate_fed_by_the_seed():
    [link] = links_fed_by_seed(turn_with(assumed=[GAIN]), [waits_for("GainLife", DRAW, who="you")])
    assert link.kind == "fed-by-seed" and link.base == 1


def test_openers_do_not_feed_candidates():
    assert links_fed_by_seed(turn_with(openers=[GAIN]), [waits_for("GainLife", DRAW)]) == []


def test_openers_do_not_add_to_what_the_seed_feeds():
    turn = turn_with(openers=[GAIN, GAIN], assumed=[GAIN])
    [link] = links_fed_by_seed(turn, [waits_for("GainLife", DRAW)])
    assert link.base == 1


def test_shared_trigger_counts_for_the_share_of_spells_in_common():
    spells = SpellRange("you", [(Card("a", types=["Instant"]), 3), (Card("b", types=["Artifact"]), 1)])
    listeners = [waits_for("Cast", DRAW, card_filter=source) for source in ("Card", "Instant", "Land")]
    everything, instants = links_fed_by_seed(turn_with(casts=[spells]), listeners)
    assert instants.base == pytest.approx(0.75 * everything.base)


def test_extra_step_is_worth_the_payoff_it_repeats():
    turn = turn_with(waits_for("Phase", DRAW, card=SEED, phase="Upkeep"))
    [link] = links_for_modifier(turn, Modifier(OTHER, "ExtraPhase", "Upkeep"))
    assert link.base == 1
    assert links_for_modifier(turn, Modifier(OTHER, "ExtraPhase", "Draw")) == []
