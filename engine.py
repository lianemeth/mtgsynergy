"""Bounded event propagation and the synergy quotient."""
from __future__ import annotations

import math
from dataclasses import replace
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from forge import Card
from lowering import END_STEP, INHERITED_AMOUNT, Event, Listener, Modifier, Use

if TYPE_CHECKING:
    from turn import TypicalTurn

# Safety caps. Loops are normally caught by cycle detection long before these.
MAX_DEPTH, MAX_EVENTS = 12, 96
MAX_PERIOD, REPEATS = 8, 3          # a loop = the same firing sequence (<= 8 long) seen 3 times

LOOP_KINDS = ("infinite", "optional", "bounded")     # hardest to stop first

# Payoff of what a listener does, by event kind (hand-set; tuned later against labels)
EFFECT_VALUE = {"Draw": 1.0, "Damage": 0.5, "LoseLife": 0.5, "GainLife": 0.15, "Token": 0.7,
                "PutCounter": 0.4, "Discard": -0.2, "Mill": 0.1, "Dies": 0.3, "Signal": 0.2}


def payoff(listener: Listener) -> float:
    return max(0.1, sum(EFFECT_VALUE.get(e.kind, 0.2) * min(e.amount if e.amount > 0 else 2, 4) / 2
                        if e.kind in ("Damage", "LoseLife", "GainLife")
                        else EFFECT_VALUE.get(e.kind, 0.2) * e.p
                        for e in listener.effects))


@dataclass
class Scenario:
    fired: Counter = field(default_factory=Counter)        # listener index -> times
    counters: Counter = field(default_factory=Counter)
    trace: list[str] = field(default_factory=list)
    produced: list[Event] = field(default_factory=list)    # events the seed's listeners created
    loop: Loop | None = None
    capped: bool = False                                   # hit a safety cap without a detected loop


@dataclass(frozen=True)
class Firing:
    """One firing of a listener, as a step in a chain of cause and effect.

    A loop is a repetition within one chain. Equal firings in separate chains only mean that
    several equal events happened side by side.
    """
    signature: tuple[int, str, str, float]     # listener index, event kind, player, amount
    counters: Counter                          # as they stood, to measure the change per cycle


@dataclass
class Loop:
    """A repeating firing sequence found by the propagator."""
    cards: list[str]                 # cards whose listeners form the cycle, in firing order
    steps: list[str]                 # one cycle, human readable
    delta: dict[str, float]          # counter change per cycle
    kind: str                        # infinite / optional / bounded

    @property
    def outcome(self) -> str:
        out = []
        if self.delta.get("opp_life_lost", 0) > 0:
            out.append("opponents lose the game")
        if self.delta.get("you_life_lost", 0) > 0:
            out.append("you lose the game")
        if self.delta.get("you_life_gained", 0) > 0:
            out.append("infinite life")
        if self.delta.get("cards_drawn", 0) > 0:
            out.append("draw your library")
        return ", ".join(out) or "repeats with no tracked effect"


def _find_period(sigs: list) -> int | None:
    for p in range(1, MAX_PERIOD + 1):
        if len(sigs) < p * REPEATS:
            break
        tail = sigs[-p:]
        if all(sigs[-p * (k + 1): len(sigs) - p * k] == tail for k in range(1, REPEATS)):
            return p
    return None


def run(seed: Card, listeners: list[Listener], start: Sequence[Event],
        mods: Sequence[Modifier] = (), *, seed_effects: Sequence[Event] = (),
        with_steps: bool = False) -> Scenario:
    """Play some events with the listeners on the battlefield, then an end step.

    `start` holds events from outside, such as one use of a candidate. `seed_effects` are events
    the seed itself makes happen. `with_steps` also fires the seed's triggers on earlier steps of
    the turn; without it, whatever fires is due to the events given.
    """
    sc = Scenario()
    # event, depth, made by the seed, and the firings that led to it, oldest first
    queue: deque[tuple[Event, int, bool, tuple[Firing, ...]]] = deque()
    if with_steps:
        for i, lst in enumerate(listeners):
            if lst.card is not seed or lst.pattern_kind != "Phase" or lst.is_end_step:
                continue
            if lst.condition is not None:
                continue                                     # nothing has happened yet this turn
            for _ in range(_step_count(mods, lst.phase)):
                sc.fired[i] += 1
                sc.trace.append(f"{lst.phase}: {lst.text[:60]}")
                queue.extend((_without_trigger(eff), 0, True, ()) for eff in lst.effects)
    queue.extend((_without_trigger(eff), 0, True, ()) for eff in seed_effects)
    queue.extend((e, 0, False, ()) for e in start)
    n = 0
    loop_depth = MAX_DEPTH
    while queue and n < MAX_EVENTS and not (sc.loop and sc.loop.kind == LOOP_KINDS[0]):
        e, depth, from_seed, causes = queue.popleft()
        if sc.loop and depth > loop_depth:
            break                    # only an equally short loop can still replace the one found
        n += 1
        if e.kind == "Damage" and e.who in ("opp", "any") and e.card is not None:
            for m in mods:                                   # damage replacement effects
                if m.kind in ("DamageAdd", "DamageMult") and _source_ok(m, e.card):
                    old = e.amount
                    e = replace(e, amount=old + m.value if m.kind == "DamageAdd" else old * m.value,
                                note=(e.note + f"; {m.card.name}").strip("; "))
        _count(sc.counters, e)
        sc.trace.append(("  " * depth) + str(e))
        if from_seed:
            sc.produced.append(e)
        for i, lst in enumerate(listeners):
            if lst.pattern_kind != "Phase" and lst.matches(e):
                if lst.limit is not None and sc.fired[i] >= lst.limit:
                    continue                                 # "only once each turn"
                sc.fired[i] += 1
                firing = Firing((i, e.kind, e.who, round(e.amount, 3)), Counter(sc.counters))
                chain = (*causes, firing)
                signatures = [cause.signature for cause in chain]
                period = _find_period(signatures)
                if period:
                    loop = _make_loop(listeners, signatures[-period:], firing.counters,
                                      chain[-1 - period].counters)
                    if sc.loop and LOOP_KINDS.index(loop.kind) >= LOOP_KINDS.index(sc.loop.kind):
                        break
                    sc.loop, loop_depth = loop, depth
                    for k, v in sc.loop.delta.items():       # it runs as long as you like
                        if v > 0:
                            sc.counters[k] = math.inf
                    sc.counters["max_life_lost"] = max(sc.counters["opp_life_lost"],
                                                       sc.counters["you_life_lost"])
                    sc.trace.append(f"  LOOP every {period} firings: {sc.loop.outcome} ({sc.loop.kind})")
                    break
                if depth < MAX_DEPTH:
                    for eff in lst.effects:
                        src = (seed if lst.card is seed else lst.card) if eff.kind == "Damage" else eff.card
                        amt = e.amount if eff.amount == INHERITED_AMOUNT else eff.amount
                        queue.append((replace(eff, amount=amt, card=src), depth + 1, lst.card is seed, chain))
    if queue and sc.loop is None:
        sc.capped = True
        sc.trace.append("  (stopped at the safety cap with no loop found)")
    for step in range(_step_count(mods, END_STEP)):
        sc.trace.append(f"End step {step + 1}")
        for i, lst in enumerate(listeners):
            if lst.is_end_step:
                if lst.condition is None or sc.counters[lst.condition[0]] >= lst.condition[1]:
                    sc.fired[i] += 1
                    sc.trace.append(f"  {seed.name}: {lst.text[:60]}")
                    sc.produced.extend(lst.effects)
    return sc


def _step_count(mods: Sequence[Modifier], phase: str | None) -> int:
    """How often a step comes round in one turn."""
    count = 1
    for mod in mods:
        if mod.kind == "ExtraPhase" and mod.value == phase:
            count += 1
    return count


def _without_trigger(effect: Event) -> Event:
    """An effect with no triggering event to take "that much" from: assume the smallest amount."""
    return replace(effect, amount=1) if effect.amount == INHERITED_AMOUNT else effect


def _make_loop(listeners: list[Listener], cycle: list[tuple], now: Counter, before: Counter) -> Loop:
    parts = [listeners[i] for i, *_ in cycle]
    if any(l.limit is not None or l.unless_cost for l in parts):
        kind = "bounded"            # a per-turn limit or a payment can stop it
    elif any(l.optional for l in parts):
        kind = "optional"           # infinite, but you choose when to stop
    else:
        kind = "infinite"           # mandatory: it runs until the game ends
    names = list(dict.fromkeys(l.card.name for l in parts))
    steps = [f"{l.card.name}: {kind_} {who} {amt:g}" for l, (_, kind_, who, amt) in zip(parts, cycle)]
    delta = {k: now[k] - before[k] for k in set(now) | set(before)
             if k != "max_life_lost" and now[k] != before[k]}
    return Loop(names, steps, delta, kind)


def _source_ok(m: Modifier, source: Card) -> bool:
    from lowering import card_matches
    return card_matches(m.source_filter, source, strict=True)


def _count(c: Counter, e: Event) -> None:
    if e.kind in ("Damage", "LoseLife"):
        amt = e.amount * e.p
        if e.who in ("opp", "any"):
            c["opp_life_lost"] += amt
        if e.who == "you":
            c["you_life_lost"] += amt
        c["max_life_lost"] = max(c["opp_life_lost"], c["you_life_lost"])
    elif e.kind == "GainLife":
        c["you_life_gained"] += e.amount
    elif e.kind == "Draw" and e.who == "you":
        c["cards_drawn"] += e.amount
    elif e.kind == "Cast":
        c["spells_cast"] += 1


# --------------------------------------------------------------------------- links & score


@dataclass
class Link:
    kind: str            # triggers / meets / contributes / amplifies / fed-by-seed / shares-trigger
    target: str          # which listener or effect it touches
    base: float          # payoff x fulfilment x reliability
    repeat: float
    mana: int
    why: str
    spec: float = 1.0

    @property
    def score(self) -> float:
        castability = 1 / (1 + 0.12 * max(0, self.mana - 3))
        return self.base * math.log1p(self.repeat) * self.spec * castability


def links_for_use(seed: Card, listeners: list[Listener], use: Use, mv: int) -> list[Link]:
    sc = run(seed, listeners, use.events)
    out = []
    mana = mv if use.label == "cast" else use.extra_mana
    for i, times in sc.fired.items():
        lst = listeners[i]
        if lst.pattern_kind == "Phase":
            continue
        out.append(Link("triggers", f"L{i}", payoff(lst) * use.reliability, use.repeat, mana,
                        f"{use.label} fires \u201c{lst.text[:55]}\u2026\u201d", ))
    for i, lst in enumerate(listeners):
        if lst.pattern_kind != "Phase" or lst.condition is None:
            continue
        counter, threshold = lst.condition
        have = sc.counters[counter]
        variable = any(e.variable for e in use.events if e.kind in ("Damage", "LoseLife"))
        if have <= 0:
            continue
        frac = min(1.0, have / threshold)
        kind = "meets" if frac >= 1 else "contributes"
        rel = use.reliability * (0.7 if variable else 1.0)
        out.append(Link(kind, f"L{i}", payoff(lst) * frac * rel, use.repeat, mana,
                        f"{use.label}: {counter.replace('_', ' ')} reaches {have:g}/{threshold}"
                        + (" (X chosen)" if variable else "")))
    return out


def links_for_modifier(turn: TypicalTurn, mod: Modifier) -> list[Link]:
    """Score a static/amplifier as what it adds to the seed's payoff on a typical turn.

    Averaged over the turn's variants, so an amplifier of a conditional trigger (such as an extra
    end step) is credited for the turns in which the condition holds.
    """
    variants = turn.variants()
    total = 0.0
    for variant in variants:
        plain, amplified = variant.play(), variant.play(modifiers=[mod])
        total += _payoff_gain(turn.listeners, plain, amplified)
    gain = total / len(variants)
    if gain <= 0:
        return []
    return [Link("amplifies", mod.kind, gain, 4, mod.card.mv,
                 f"{mod.text[:70]} \u2192 seed payoff +{gain:.2f} per typical turn")]


def links_fed_by_seed(turn: TypicalTurn, cand_listeners: list[Listener]) -> list[Link]:
    """Reverse direction: what the seed does on a typical turn triggers the candidate."""
    alone = turn.play()
    links: list[Link] = []
    for candidate in cand_listeners:
        if candidate.pattern_kind == "Cast":
            link = _shared_trigger_link(turn, candidate)
        else:
            link = _fed_link(turn, alone, candidate)
        if link is not None:
            links.append(link)
    return links


def _shared_trigger_link(turn: TypicalTurn, candidate: Listener) -> Link | None:
    """Both cards reward casting the same spells: a theme link, weaker than feeding each other."""
    share = turn.shared_casts(candidate)
    if share == 0:
        return None
    return Link("shares-trigger", "Cast", 0.25 * share * payoff(candidate), 2, candidate.card.mv,
                f"also triggers on {share:.0%} of the seed's spells: \u201c{candidate.text[:50]}\u2026\u201d")


def _fed_link(turn: TypicalTurn, alone: Scenario, candidate: Listener) -> Link | None:
    feeding = next((event for event in alone.produced if candidate.matches(event)), None)
    if feeding is None:
        return None
    # seed and candidate together, so chains through both appear
    joint = turn.play([candidate])
    seed_gain = _payoff_gain(turn.listeners, alone, joint)
    # the openers come from the rest of the deck: what they trigger is not the seed's doing
    by_openers = run(turn.seed, [candidate], turn.openers).fired[0]
    by_seed = max(joint.fired[len(turn.listeners)] - by_openers, 1)
    own = payoff(candidate) * min(by_seed, 3)
    why = f"seed's {feeding.kind} feeds \u201c{candidate.text[:50]}\u2026\u201d"
    if seed_gain > 0:
        why += f"; that loops back and adds {seed_gain:.2f} seed payoff"
    return Link("fed-by-seed", candidate.mode, own + seed_gain, 2, candidate.card.mv, why)


def _payoff_gain(listeners: list[Listener], before: Scenario, after: Scenario) -> float:
    """How much more the seed's listeners pay off in one scenario than in another."""
    gain = 0.0
    for index, listener in enumerate(listeners):
        gain += payoff(listener) * (after.fired[index] - before.fired[index])
    return gain


def synergy_quotient(links: list[Link], decay: float = 0.6) -> float:
    best: dict[tuple[str, str], Link] = {}
    for l in links:                                    # merge same link kind on same target
        k = (l.kind, l.target)
        if k not in best or l.score > best[k].score:
            best[k] = l
    ranked = sorted(best.values(), key=lambda l: -l.score)
    return sum(l.score * decay ** i for i, l in enumerate(ranked))
