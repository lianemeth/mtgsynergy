"""Forge card filters as SQL conditions.

A Forge filter such as `Creature.Red+cmcGE3,Land` lists alternatives (`,`), each a base type with
properties (`.` and `+`). `lowering.card_matches` is the reference for what a filter accepts. SQL
can express only some properties; the others are left out, so a condition may accept more cards
than `card_matches` but never fewer. Rows found through one are checked again with `matches`.
"""
from __future__ import annotations

import operator
import re
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import ColumnElement, and_, any_, literal, or_
from sqlalchemy.dialects.postgresql import psycopg

from forge import CARD_TYPES, Card
from lowering import _COLOR_WORDS, _TYPE_WORDS, card_matches

MANA_VALUE = re.compile(r"cmc(GE|LE|EQ|GT|LT)(\d+)$")
COMPARISONS = {"GE": operator.ge, "LE": operator.le, "EQ": operator.eq,
               "GT": operator.gt, "LT": operator.lt}
PERMANENT_TYPES = CARD_TYPES - {"Instant", "Sorcery"}


class CardColumns(Protocol):
    """The columns a condition reads; `db.models.CardRecord` has them."""
    types: Any
    colors: Any
    mv: Any


@dataclass(frozen=True)
class FilterAlternative:
    """One alternative of a filter: a base type and the properties that must all hold."""
    base: str
    properties: tuple[str, ...]

    @classmethod
    def parse(cls, source: str) -> FilterAlternative:
        base, _, properties = source.strip().partition(".")
        return cls(base, tuple(filter(None, properties.split("+"))))

    def condition(self, cards: type[CardColumns]) -> ColumnElement[bool] | None:
        """The part SQL can express, or None if that is nothing."""
        parts: list[ColumnElement[bool]] = []
        base = self._base_condition(cards)
        if base is not None:
            parts.append(base)
        for name in self.properties:
            part = self._property_condition(name, cards)
            if part is not None:
                parts.append(part)
        return and_(*parts) if parts else None

    def _base_condition(self, cards: type[CardColumns]) -> ColumnElement[bool] | None:
        if self.base in _TYPE_WORDS:
            return cards.types.contains([self.base])
        if self.base == "Permanent":
            return cards.types.overlap(sorted(PERMANENT_TYPES))
        return None

    @staticmethod
    def _property_condition(name: str, cards: type[CardColumns]) -> ColumnElement[bool] | None:
        mana_value = MANA_VALUE.match(name)
        if mana_value:
            compare = COMPARISONS[mana_value.group(1)]
            return compare(cards.mv, int(mana_value.group(2)))
        if name in _TYPE_WORDS:
            return cards.types.contains([name])
        excluded_type = name.removeprefix("non")
        if excluded_type != name and excluded_type in _TYPE_WORDS:
            return ~cards.types.contains([excluded_type])
        color = _COLOR_WORDS.get(name.removesuffix("Source"))
        if color:
            return literal(color) == any_(cards.colors)
        return None


class CardFilter:
    """A parsed Forge filter. An empty filter accepts every card."""

    def __init__(self, source: str | None) -> None:
        self.source = source
        self.alternatives: list[FilterAlternative] = []
        if source:
            for alternative in source.split(","):
                self.alternatives.append(FilterAlternative.parse(alternative))

    def matches(self, card: Card) -> bool:
        return card_matches(self.source, card)

    def tree(self) -> dict[str, Any] | None:
        """The whole filter as JSON, including what SQL can't express."""
        if not self.alternatives:
            return None
        alternatives = []
        for alternative in self.alternatives:
            alternatives.append({"base": alternative.base, "all": list(alternative.properties)})
        return {"any": alternatives}

    def condition(self, cards: type[CardColumns]) -> ColumnElement[bool] | None:
        """SQL condition over the card columns, or None when it would accept every card."""
        conditions: list[ColumnElement[bool]] = []
        for alternative in self.alternatives:
            condition = alternative.condition(cards)
            if condition is None:
                return None          # this alternative accepts any card, so the whole filter does
            conditions.append(condition)
        return or_(*conditions) if conditions else None

    def sql(self, cards: type[CardColumns]) -> str | None:
        """The condition as text with its values inlined, for storing next to the filter."""
        condition = self.condition(cards)
        if condition is None:
            return None
        compiled = condition.compile(dialect=psycopg.dialect(), compile_kwargs={"literal_binds": True})
        return str(compiled)
