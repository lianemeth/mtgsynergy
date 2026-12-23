"""What one CLI run needs: the lowered seed, its candidate pool and the coverage numbers.

`from_files` builds it by parsing Forge scripts; `db.loader.load_dataset` reads the same thing
from a database snapshot.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from forge import NON_DECK_TYPES, legal_pool, load_cards
from lowering import LoweredCard, lower_card


@dataclass
class Coverage:
    """Measured over the whole legal pool, all colours."""
    cards: int
    fully_lowered: int
    big_spells: int              # noncreature spells with MV >= 3
    unknown: Counter[str]        # unlowered API or `T:<Mode>` -> occurrences


@dataclass
class Dataset:
    seed: LoweredCard
    pool: list[LoweredCard]              # candidates, in the order that breaks score ties
    named: dict[str, LoweredCard]        # the requested names that exist, in the pool or not
    coverage: Coverage


def from_files(forge_res: str, seed_name: str, names: Iterable[str] = ()) -> Dataset:
    cards = load_cards(forge_res + "/cardsfolder")
    legal = legal_pool(forge_res + "/editions")
    seed = cards[seed_name]
    ident = seed.color_identity
    full = [lower_card(c) for n, c in cards.items()
            if n in legal and not (set(c.types) & NON_DECK_TYPES)]
    pool = [l for l in full if l.card.name != seed.name and not l.card.name.startswith("A-")
            and l.card.color_identity <= ident]
    coverage = Coverage(
        cards=len(full),
        fully_lowered=sum(not l.unknown for l in full),
        big_spells=sum(l.card.is_spell and "Creature" not in l.card.card_types and l.card.mv >= 3
                       for l in full),
        unknown=Counter(node for l in full for node in l.unknown))
    return Dataset(lower_card(seed), pool, {n: lower_card(cards[n]) for n in names if n in cards},
                   coverage)
