"""Compile Forge Valid strings into SQL predicates over the `cards` columns.

The predicate may accept more cards than `lowering.card_matches` (non-strict), never fewer, so
callers re-check the returned rows in Python. Anything not listed in `_property_sql` / `_base_sql`
is left out, which only loosens the predicate.
"""
from __future__ import annotations

import re
from typing import Any

from forge import CARD_TYPES
from lowering import _COLOR_WORDS, _TYPE_WORDS

_OPS = {"GE": ">=", "LE": "<=", "EQ": "=", "GT": ">", "LT": "<"}
_PERMANENT = ", ".join(f"'{t}'" for t in sorted(CARD_TYPES - {"Instant", "Sorcery"}))


def filter_tree(spec: str | None) -> dict[str, Any] | None:
    """`Card.nonCreature+cmcGE3,Land` -> {"any": [{"base": "Card", "all": [...]}, ...]}"""
    if not spec:
        return None
    alts = []
    for alt in spec.split(","):
        base, _, props = alt.strip().partition(".")
        alts.append({"base": base, "all": [p for p in props.split("+") if p]})
    return {"any": alts}


def _base_sql(base: str) -> str | None:
    if base in _TYPE_WORDS:
        return f"'{base}' = ANY(types)"
    if base == "Permanent":
        return f"types && ARRAY[{_PERMANENT}]"
    return None


def _property_sql(prop: str) -> str | None:
    # same tests, in the same order, as card_matches; only fixed words and integers reach the SQL
    if m := re.match(r"cmc(GE|LE|EQ|GT|LT)(\d+)$", prop):
        return f"mv {_OPS[m.group(1)]} {int(m.group(2))}"
    if prop.startswith("non") and prop[3:] in _TYPE_WORDS:
        return f"NOT '{prop[3:]}' = ANY(types)"
    if prop in _TYPE_WORDS:
        return f"'{prop}' = ANY(types)"
    if (color := _COLOR_WORDS.get(prop.removesuffix("Source"))):
        return f"'{color}' = ANY(colors)"
    return None


def compile_filter(spec: str | None) -> str | None:
    """SQL predicate for a filter, or None when it can't restrict anything."""
    tree = filter_tree(spec)
    if tree is None:
        return None
    alts: list[str] = []
    for alt in tree["any"]:
        parts = [s for s in (_base_sql(alt["base"]), *map(_property_sql, alt["all"])) if s]
        if not parts:
            return None              # this alternative accepts any card, so the OR does too
        alts.append(" AND ".join(parts))
    alts = list(dict.fromkeys(alts))
    return alts[0] if len(alts) == 1 else " OR ".join(f"({a})" for a in alts)
