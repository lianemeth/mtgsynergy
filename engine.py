"""Bounded event propagation and the synergy quotient."""
from __future__ import annotations

import math
from dataclasses import replace
from collections import Counter, deque
from dataclasses import dataclass, field

from forge import Card
from lowering import Event, Listener, Modifier, Use

# Safety caps. Loops are normally caught by cycle detection long before these.
MAX_DEPTH, MAX_EVENTS = 12, 96
MAX_PERIOD, REPEATS = 8, 3          # a loop = the same firing sequence (<= 8 long) seen 3 times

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


def run(seed: Card, listeners: list[Listener], start: list[Event],
        mods: list[Modifier] = ()) -> Scenario:
    """Play one use of a card with the seed on the battlefield, then an end step."""
    sc = Scenario()
    queue = deque((e, 0, False) for e in start)
    n = 0
    sigs: list[tuple] = []           # one entry per listener firing
    snaps: list[Counter] = []        # counters at each firing, to measure the per-cycle change
    who_fired: list[int] = []
    while queue and n < MAX_EVENTS and sc.loop is None:
        e, depth, from_seed = queue.popleft()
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
                sigs.append((i, e.kind, e.who, round(e.amount, 3)))
                snaps.append(Counter(sc.counters))
                who_fired.append(i)
                period = _find_period(sigs)
                if period:
                    sc.loop = _make_loop(listeners, sigs[-period:], snaps[-1], snaps[-1 - period])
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
                        amt = e.amount if eff.amount == -1 else eff.amount
                        queue.append((replace(eff, amount=amt, card=src), depth + 1, lst.card is seed))
    if queue and sc.loop is None:
        sc.capped = True
        sc.trace.append("  (stopped at the safety cap with no loop found)")
    end_steps = 1 + sum(1 for m in mods if m.kind == "ExtraPhase" and m.value == "End of Turn")
    for step in range(end_steps):
        sc.trace.append(f"End step {step + 1}")
        for i, lst in enumerate(listeners):
            if lst.pattern_kind == "Phase" and (lst.phase or "").startswith("End"):
                if lst.condition is None or sc.counters[lst.condition[0]] >= lst.condition[1]:
                    sc.fired[i] += 1
                    sc.trace.append(f"  {seed.name}: {lst.text[:60]}")
                    sc.produced.extend(lst.effects)
    return sc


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


def links_for_modifier(seed: Card, listeners: list[Listener], mod: Modifier) -> list[Link]:
    """Score a static/amplifier as the payoff delta on typical seed turns.

    Two probe turns: one qualifying spell, and two (enough to meet a 4-life
    threshold). Averaging them credits amplifiers that only matter once the
    seed's condition is met, such as an extra end step.
    """
    deltas = []
    for probe in ([Event("Cast", "you", 1, card=_PROBE)],
                  [Event("Cast", "you", 1, card=_PROBE), Event("Cast", "you", 1, card=_PROBE)]):
        base, with_mod = run(seed, listeners, probe), run(seed, listeners, probe, [mod])
        deltas.append(sum(payoff(listeners[i]) * (with_mod.fired[i] - base.fired[i])
                          for i in with_mod.fired))
    delta = sum(deltas) / len(deltas)
    if delta <= 0:
        return []
    return [Link("amplifies", mod.kind, delta, 4, mod.card.mv,
                 f"{mod.text[:70]} \u2192 seed payoff +{delta:.2f} per qualifying turn")]


def links_fed_by_seed(seed: Card, listeners: list[Listener], cand_listeners: list[Listener]) -> list[Link]:
    """Reverse direction: the seed's own outputs trigger the candidate."""
    probe = [Event("Cast", "you", 1, card=_PROBE)]
    sc = run(seed, listeners, probe)
    out = []
    for cl in cand_listeners:
        if cl.pattern_kind == "Cast":
            # both cards care about the same casts: a theme link, weaker
            if seed_cast_filter(listeners) and any(cl.matches(e) for e in [probe[0]]):
                out.append(Link("shares-trigger", "Cast", 0.25 * payoff(cl), 2, cl.card.mv,
                                f"also rewards casting noncreature spells: \u201c{cl.text[:50]}\u2026\u201d"))
            continue
        hits = [e for e in sc.produced if cl.matches(e)]
        if not hits:
            continue
        # joint scenario: seed and candidate listeners together, so chains through both appear
        joint = run(seed, listeners + [cl], probe)
        seed_gain = sum(payoff(listeners[i]) * (joint.fired[i] - sc.fired[i]) for i in range(len(listeners)))
        own = payoff(cl) * min(joint.fired[len(listeners)], 3)
        why = f"seed's {hits[0].kind} feeds \u201c{cl.text[:50]}\u2026\u201d"
        if seed_gain > 0:
            why += f"; that loops back and adds {seed_gain:.2f} seed payoff"
        out.append(Link("fed-by-seed", cl.mode, own + seed_gain, 2, cl.card.mv, why))
    return out


def seed_cast_filter(listeners):
    return next((l.card_filter for l in listeners if l.pattern_kind == "Cast"), None)


class _ProbeCard(Card):
    pass


# A generic qualifying spell, used to probe what the seed does on an ordinary turn
_PROBE = _ProbeCard(name="(any noncreature spell, MV 3)", mana_cost="2 U", types=["Sorcery"])


def synergy_quotient(links: list[Link], decay: float = 0.6) -> float:
    best: dict[tuple[str, str], Link] = {}
    for l in links:                                    # merge same link kind on same target
        k = (l.kind, l.target)
        if k not in best or l.score > best[k].score:
            best[k] = l
    ranked = sorted(best.values(), key=lambda l: -l.score)
    return sum(l.score * decay ** i for i, l in enumerate(ranked))
