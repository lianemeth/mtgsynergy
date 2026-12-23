"""Turn lowered objects into JSON values and back."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from forge import Card
from lowering import Event


def to_json(e: Event) -> dict[str, Any]:
    """Every Event field; the card is stored by name."""
    return {"kind": e.kind, "who": e.who, "amount": e.amount, "variable": e.variable,
            "card_name": e.card.name if e.card is not None else None,
            "note": e.note, "p": e.p, "subtype": e.subtype}


def from_json(d: Mapping[str, Any], cards: Mapping[str, Card]) -> Event:
    """Rebuild an event, resolving its card in `cards` (the propagator compares cards by identity)."""
    fields = dict(d)
    name = fields.pop("card_name")
    return Event(**fields, card=cards[name] if name is not None else None)


def condition_to_json(cond: tuple[str, int] | None) -> dict[str, Any] | None:
    return {"counter": cond[0], "op": ">=", "value": cond[1]} if cond else None


def condition_from_json(d: Mapping[str, Any] | None) -> tuple[str, int] | None:
    return (d["counter"], d["value"]) if d else None


# Card fields kept whole in cards.raw: the script lines, plus the text the derived metadata
# (colour identity) is computed from.
RAW_FIELDS = ("abilities", "triggers", "statics", "replacements", "svars",
              "oracle", "other_faces", "deck_has", "deck_needs")


def raw_to_json(card: Card) -> dict[str, Any]:
    return {f: getattr(card, f) for f in RAW_FIELDS}
