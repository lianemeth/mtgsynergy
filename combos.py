"""Find loops (infinite or repeatable combos) among candidate cards, started by the seed.

Two stages, as in the design doc:
  1. Graph: an edge A -> B when one of listener A's effects would trigger listener B.
     A 2-cycle A -> B -> A between two different cards is a loop candidate.
  2. Confirm: play the seed's typical turn with both listeners on the battlefield and let
     the propagator's cycle detection decide; it also classifies the loop.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace

from engine import _PROBE, Loop, run
from forge import Card
from lowering import Event, Listener

# a listener waiting for this kind can be triggered by these event kinds (taxonomy)
TRIGGERED_BY = {"LoseLife": ("LoseLife", "Damage")}


@dataclass
class Combo:
    cards: list[Card]
    loop: Loop
    started_by_seed: bool

    @property
    def total_mv(self) -> int:
        return sum(c.mv for c in self.cards)


def _edges(listeners: list[Listener]) -> dict[int, set[int]]:
    by_kind: dict[str, list[int]] = defaultdict(list)
    for j, b in enumerate(listeners):
        if b.pattern_kind not in ("Phase", "Cast"):
            for k in TRIGGERED_BY.get(b.pattern_kind, (b.pattern_kind,)):
                by_kind[k].append(j)
    out: dict[int, set[int]] = defaultdict(set)
    for i, a in enumerate(listeners):
        for eff in a.effects:
            probe = replace(eff, amount=eff.amount if eff.amount > 0 else 1,
                            card=eff.card if eff.card is not None else a.card)
            for j in by_kind.get(eff.kind, ()):
                if listeners[j].card is not a.card and listeners[j].matches(probe):
                    out[i].add(j)
    return out


def find_combos(seed: Card, seed_listeners: list[Listener],
                pool_listeners: list[Listener]) -> list[Combo]:
    edges = _edges(pool_listeners)
    seen, combos = set(), []
    for i, targets in edges.items():
        for j in targets:
            if i not in edges.get(j, ()):
                continue
            a, b = pool_listeners[i], pool_listeners[j]
            key = frozenset((a.card.name, b.card.name))
            if key in seen:
                continue
            seen.add(key)
            # can the seed's own turn start it?
            sc = run(seed, seed_listeners + [a, b], [Event("Cast", "you", 1, card=_PROBE)])
            started = sc.loop is not None
            if not started:
                # some other event of the kind A waits for would have to start it
                kind = "Damage" if a.pattern_kind == "LoseLife" else a.pattern_kind
                sc = run(seed, [a, b], [Event(kind, a.who or "any", 1, card=a.card)])
            if sc.loop:
                combos.append(Combo([a.card, b.card], sc.loop, started))
    rank = {"infinite": 0, "optional": 1, "bounded": 2}
    combos.sort(key=lambda c: (not c.started_by_seed, rank[c.loop.kind], c.total_mv))
    return combos
