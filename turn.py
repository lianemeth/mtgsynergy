"""The typical turn of a commander, derived from its own triggers.

Several questions need to know what a commander does when nothing special is going on: which
candidates its output feeds, what an amplifier adds, which loops it starts by itself. A
`TypicalTurn` answers them for any commander. It is the smallest turn in which each of its
triggers goes off, built from three sources:

    steps      triggers on a step of the turn (upkeep, draw, end step) fire when it comes round
    assumed    effects of triggers whose cause the event model can't express, such as attacking;
               the cause is assumed to happen once
    openers    for each trigger that is still silent, one event of the kind it waits for,
               supplied by the rest of the deck

Only steps, assumed effects and what follows from them count as produced by the commander. An
opener doesn't: the commander needs it but doesn't make it.
"""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from engine import Scenario, run
from forge import Card
from lowering import Event, Listener, LoweredCard, Modifier, card_matches


@dataclass(frozen=True)
class SpellRange:
    """The spells in a pool that set off a cast trigger, grouped by kind.

    A kind is what filters can check: types, mana value and colours. Each is represented by a
    blank card without rules text.
    """
    caster: str                          # you / opp / any
    kinds: list[tuple[Card, int]]        # blank card and number of such spells, most common first

    @classmethod
    def of(cls, listener: Listener, pool: Iterable[Card]) -> SpellRange:
        """Collect the spells a listener's filter accepts.

        Spells that certainly pass are preferred. Filters on things the parser can't check, such as
        the zone a spell is cast from, fall back to all spells that may pass.
        """
        certain: Counter[tuple] = Counter()
        possible: Counter[tuple] = Counter()
        costs: dict[tuple, str] = {}
        for card in pool:
            if not card.is_spell or not card_matches(listener.card_filter, card):
                continue
            kind = (card.mv, tuple(card.types), tuple(sorted(card.colors)))
            costs.setdefault(kind, card.mana_cost)
            possible[kind] += 1
            if card_matches(listener.card_filter, card, strict=True):
                certain[kind] += 1

        counts = certain or possible
        kinds: list[tuple[Card, int]] = []
        for kind in sorted(counts, key=lambda kind: (-counts[kind], kind)):
            mana_value, types, _ = kind
            name = f"(typical spell: {' '.join(types)}, MV {mana_value})"
            kinds.append((Card(name=name, mana_cost=costs[kind], types=list(types)), counts[kind]))
        return cls(listener.who or "you", kinds)

    def most_common(self) -> Card | None:
        return self.kinds[0][0] if self.kinds else None

    def share_triggering(self, listener: Listener) -> float:
        """The share of these spells that also sets off another listener."""
        total = matching = 0
        for spell, count in self.kinds:
            total += count
            if listener.matches(Event("Cast", self.caster, card=spell)):
                matching += count
        return matching / total if total else 0.0


@dataclass(frozen=True)
class TypicalTurn:
    seed: Card
    listeners: list[Listener]            # the seed's own, as far as they work on the battlefield
    openers: list[Event]
    assumed: list[Event]
    casts: list[SpellRange]              # one per cast trigger of the seed

    @classmethod
    def of(cls, seed: LoweredCard, pool: Iterable[Card]) -> TypicalTurn:
        """Derive the turn. `pool` holds the cards the seed's deck is built from."""
        cards = list(pool)
        turn = cls(seed.card, seed.battlefield_listeners(), [], seed.effects_without_listener(), [])
        for index, listener in enumerate(turn.listeners):
            if listener.pattern_kind == "Phase":
                continue
            opener = cls._opener(listener)
            if listener.pattern_kind == "Cast":
                spells = SpellRange.of(listener, cards)
                turn = replace(turn, casts=[*turn.casts, spells])
                opener = replace(opener, card=spells.most_common())
                if opener.card is None:
                    continue             # no spell sets it off, such as "when you cast this"
            if turn.play().fired[index]:
                continue
            if listener.matches(opener):
                turn = replace(turn, openers=[*turn.openers, opener])
            else:
                turn = replace(turn, assumed=[*turn.assumed, *listener.effects])
        return turn

    @staticmethod
    def _opener(listener: Listener) -> Event:
        """The smallest event of the kind a listener waits for; a cast still needs its spell."""
        opener = Event(listener.pattern_kind, listener.who or "you", subtype=listener.counter_type)
        if listener.pattern_kind == "Signal":
            return replace(opener, note=listener.mode)
        if listener.self_only:
            return replace(opener, card=listener.card, note="on self")
        return opener

    def shared_casts(self, candidate: Listener) -> float:
        """How many of the spells that trigger the seed also trigger a candidate, from 0 to 1."""
        shares = [spells.share_triggering(candidate) for spells in self.casts]
        return max(shares, default=0.0)

    def play(self, others: Sequence[Listener] = (), modifiers: Sequence[Modifier] = ()) -> Scenario:
        """Play the turn, optionally with other cards' listeners and modifiers on the battlefield.

        In the result, the seed's listeners come first, followed by `others`.
        """
        return run(self.seed, [*self.listeners, *others], self.openers, modifiers,
                   seed_effects=self.assumed, with_steps=True)

    def variants(self) -> list[TypicalTurn]:
        """This turn, and a busier one if a condition needs more than this turn provides."""
        busier = self._until_conditions_hold()
        return [self] if busier is None else [self, busier]

    def _until_conditions_hold(self) -> TypicalTurn | None:
        """Repeat the openers as often as the seed's own thresholds ask for, if that can work."""
        with_openers = self.play().counters
        without_openers = replace(self, openers=[]).play().counters
        repeats = 1
        for listener in self.listeners:
            if listener.condition is None:
                continue
            counter, threshold = listener.condition
            missing = threshold - with_openers[counter]
            gained = with_openers[counter] - without_openers[counter]
            if missing > 0 and gained > 0:
                repeats = max(repeats, 1 + math.ceil(missing / gained))
        return replace(self, openers=self.openers * repeats) if repeats > 1 else None

    def __str__(self) -> str:
        parts: list[str] = []
        for listener in self.listeners:
            if listener.pattern_kind == "Phase":
                parts.append(f"{listener.phase} trigger")
        for event in self.assumed:
            parts.append(f"{event} (cause assumed)")
        for event in self.openers:
            parts.append(str(event))
        return ", ".join(parts) or "nothing"
