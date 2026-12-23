"""Read lowered cards back from a snapshot as the objects the engine works on."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from contextlib import nullcontext

import psycopg

from dataset import Coverage, Dataset
from db import connect
from db.filter_sql import compile_filter
from db.serialise import condition_from_json, from_json
from forge import CARD_TYPES, NON_DECK_TYPES, Card
from lowering import Listener, LoweredCard, Modifier, Use, card_matches

# the cards coverage is measured over; candidates are a subset
_LEGAL = "snapshot_id = %(snapshot)s AND in_legal_pool AND NOT types && %(non_deck)s"


def latest_snapshot(conn: psycopg.Connection) -> int:
    if conn.execute("SELECT to_regclass('snapshots')").fetchone()[0] is not None:
        row = conn.execute("SELECT max(id) FROM snapshots").fetchone()
        if row[0] is not None:
            return row[0]
    raise SystemExit("The database has no snapshot yet; run python -m db.importer first.")


def _load(conn: psycopg.Connection, where: str, args: dict) -> list[LoweredCard]:
    by_id: dict[int, LoweredCard] = {}
    for cid, name, cost, types, subtypes, keywords, path, unknown, raw in conn.execute(
            f"""SELECT id, name, mana_cost, types, subtypes, keywords, script_path, unknown_nodes, raw
                FROM cards WHERE {where} ORDER BY position""", args):
        card = Card(name=name, mana_cost=cost or "", types=types + subtypes, keywords=keywords,
                    path=path, **raw)
        by_id[cid] = LoweredCard(card, {}, [], [], unknown)
    ids = (list(by_id),)

    for (cid, ordinal, mode, kind, who, phase, filt, source, cond, effects, optional, limit,
         unless, self_only, counter_type, combat, text) in conn.execute(
            """SELECT card_id, ordinal, forge_mode, pattern_kind, who, phase, filter_src,
                      source_filter, condition, effects, optional, "limit", unless_cost, self_only,
                      counter_type, combat_only, description
               FROM listeners WHERE card_id = ANY(%s) ORDER BY card_id, ordinal""", ids):
        low = by_id[cid]
        own = {low.card.name: low.card}          # lowering only ever refers to the card itself
        low.listeners_at[ordinal] = Listener(
            card=low.card, mode=mode, pattern_kind=kind, who=who, card_filter=filt,
            source_filter=source, phase=phase, condition=condition_from_json(cond),
            effects=[from_json(e, own) for e in effects], text=text or "", combat_only=combat,
            optional=optional, limit=limit, unless_cost=unless, self_only=self_only,
            counter_type=counter_type or "")

    for cid, label, events, repeat, extra_mana, reliability in conn.execute(
            """SELECT card_id, label, events, repeat, extra_mana, reliability
               FROM uses WHERE card_id = ANY(%s) ORDER BY card_id, ordinal""", ids):
        low = by_id[cid]
        own = {low.card.name: low.card}
        low.uses.append(Use(low.card, label, [from_json(e, own) for e in events], repeat,
                            extra_mana, reliability))

    for cid, kind, value, source, text in conn.execute(
            """SELECT card_id, kind, value, source_filter, description
               FROM modifiers WHERE card_id = ANY(%s) ORDER BY card_id, ordinal""", ids):
        low = by_id[cid]
        low.modifiers.append(Modifier(low.card, kind, value if kind == "ExtraPhase" else int(value),
                                      source, text or ""))
    return list(by_id.values())


def load_pool(snapshot_id: int, color_identity: Iterable[str], card_filter: str | None = None,
              conn: psycopg.Connection | None = None) -> list[LoweredCard]:
    """Commander-legal candidates within a colour identity, in ranking tie-break order.

    `card_filter` (a listener's Forge filter) keeps only matching cards: its SQL form narrows the
    query, then `card_matches` decides. The CLI doesn't pass one, because a card can link to the
    seed without matching its cast filter and specificity is measured over the whole pool.
    """
    where = _LEGAL + " AND color_identity <@ %(identity)s::char(1)[] AND NOT starts_with(name, 'A-')"
    if predicate := compile_filter(card_filter):
        where += f" AND ({predicate})"
    args = {"snapshot": snapshot_id, "non_deck": sorted(NON_DECK_TYPES),
            "identity": sorted(color_identity)}
    with nullcontext(conn) if conn else connect() as c:
        pool = _load(c, where, args)
    return [l for l in pool if card_matches(card_filter, l.card)] if card_filter else pool


def load_named(conn: psycopg.Connection, snapshot_id: int,
               names: Iterable[str]) -> dict[str, LoweredCard]:
    """Cards by name, whether legal or not; names the snapshot doesn't have are left out."""
    found = _load(conn, "snapshot_id = %(snapshot)s AND name = ANY(%(names)s)",
                  {"snapshot": snapshot_id, "names": list(names)})
    return {l.card.name: l for l in found}


def load_coverage(conn: psycopg.Connection, snapshot_id: int) -> Coverage:
    args = {"snapshot": snapshot_id, "non_deck": sorted(NON_DECK_TYPES),
            "card_types": sorted(CARD_TYPES)}
    cards, fully_lowered = conn.execute(
        "SELECT card_count, fully_lowered FROM snapshots WHERE id = %s", (snapshot_id,)).fetchone()
    big_spells = conn.execute(
        f"""SELECT count(*) FROM cards WHERE {_LEGAL} AND mv >= 3
              AND types && %(card_types)s AND NOT types && ARRAY['Land', 'Creature']""",
        args).fetchone()[0]
    unknown = Counter(node for (nodes,) in conn.execute(
        f"SELECT unknown_nodes FROM cards WHERE {_LEGAL} AND unknown_nodes <> '{{}}' ORDER BY position",
        args) for node in nodes)
    return Coverage(cards, fully_lowered, big_spells, unknown)


def load_dataset(seed_name: str, names: Iterable[str] = (),
                 conn: psycopg.Connection | None = None) -> Dataset:
    """The database counterpart of `dataset.from_files`, for the latest snapshot."""
    with nullcontext(conn) if conn else connect() as c:
        snapshot_id = latest_snapshot(c)
        named = load_named(c, snapshot_id, {seed_name, *names})
        seed = named[seed_name]
        pool = [l for l in load_pool(snapshot_id, seed.card.color_identity, conn=c)
                if l.card.name != seed_name]
        return Dataset(seed, pool, named, load_coverage(c, snapshot_id))
