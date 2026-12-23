"""The input of one ranking run, independent of where it comes from.

`Dataset.from_files` builds it by parsing and lowering Forge scripts. `db.models.Snapshot.dataset`
builds an equal one from the database, so the engine and the CLI never know which was used.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from forge import legal_pool, load_cards
from lowering import LoweredCard


@dataclass
class Coverage:
    """How much of the legal pool, in all colours, the lowering tables understand."""
    cards: int = 0
    fully_lowered: int = 0
    unknown: Counter[str] = field(default_factory=Counter)   # unlowered node -> occurrences

    @classmethod
    def measure(cls, lowered_cards: Iterable[LoweredCard]) -> Coverage:
        coverage = cls()
        for lowered in lowered_cards:
            coverage.cards += 1
            coverage.unknown.update(lowered.unknown)
            if lowered.is_fully_lowered:
                coverage.fully_lowered += 1
        return coverage

    @property
    def share(self) -> float:
        return self.fully_lowered / self.cards if self.cards else 0.0


@dataclass
class Dataset:
    """A seed, the candidates to rank for it, and the coverage of the pool they come from."""
    seed: LoweredCard
    pool: list[LoweredCard]              # candidates, in the order that breaks score ties
    named: dict[str, LoweredCard]        # the requested names that exist, in the pool or not
    coverage: Coverage

    @classmethod
    def from_files(cls, forge_res: str, seed_name: str, names: Iterable[str] = ()) -> Dataset:
        cards = load_cards(forge_res + "/cardsfolder")
        if seed_name not in cards:
            raise LookupError(f"Forge has no card named {seed_name!r}")
        seed = LoweredCard.from_card(cards[seed_name])
        legal_names = legal_pool(forge_res + "/editions")

        legal: list[LoweredCard] = []
        for name, card in cards.items():
            if name in legal_names and card.is_deck_card:
                legal.append(LoweredCard.from_card(card))

        identity = seed.card.color_identity
        pool: list[LoweredCard] = []
        for lowered in legal:
            card = lowered.card
            if card.name == seed_name or card.is_rebalanced:
                continue
            if card.color_identity <= identity:
                pool.append(lowered)

        named: dict[str, LoweredCard] = {}
        for name in names:
            if name in cards:
                named[name] = LoweredCard.from_card(cards[name])
        return cls(seed, pool, named, Coverage.measure(legal))
