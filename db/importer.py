"""Import parsed and lowered Forge cards into PostgreSQL as a new snapshot.

usage: python -m db.importer --forge vendor/forge/forge-gui/res [--full]

Only scripts whose git blob sha changed since the latest snapshot are parsed; the other rows are
copied from it inside the database. A change to the code that shapes the rows re-imports everything.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from db import connect
from db.filter_sql import compile_filter, filter_tree
from db.migrate import migrate
from db.serialise import condition_to_json, raw_to_json, to_json
from forge import CARD_TYPES, NON_DECK_TYPES, Card, legal_pool, parse_script
from lowering import Event, LoweredCard, lower_card

ROOT = Path(__file__).resolve().parent.parent
LOCK_KEY = 0x6D7467_02             # one import at a time

CARD_COLUMNS = ("id", "snapshot_id", "position", "name", "script_path", "script_sha", "mana_cost",
                "mv", "colors", "color_identity", "types", "subtypes", "is_commander",
                "in_legal_pool", "keywords", "deck_has", "unknown_nodes", "raw")
LISTENER_COLUMNS = ("id", "card_id", "ordinal", "forge_mode", "pattern_kind", "who", "phase",
                    "filter_src", "filter_sql", "filter_tree", "source_filter", "condition",
                    "effects", "optional", "limit", "unless_cost", "self_only", "counter_type",
                    "combat_only", "description")
USE_COLUMNS = ("id", "card_id", "ordinal", "label", "events", "repeat", "extra_mana", "reliability")
MODIFIER_COLUMNS = ("card_id", "ordinal", "kind", "value", "source_filter", "description")
EVENT_COLUMNS = ("card_id", "kind", "who", "amount", "variable", "subtype", "via_listener", "via_use")


@dataclass
class ImportResult:
    snapshot_id: int
    created: bool                # False: nothing changed, the latest snapshot still stands
    parsed: int                  # cards parsed and lowered in this run
    copied: int                  # cards copied from the previous snapshot
    removed: int                 # cards in the previous snapshot that are gone


@dataclass
class _Stored:
    """A card in the previous snapshot."""
    id: int
    name: str
    sha: str
    position: int
    legal: bool


@dataclass
class _Parsed:
    path: str
    sha: str
    card: Card


def engine_version() -> str:
    """Hash of the code that decides what the rows contain.

    A git commit would miss uncommitted edits and force a full import after unrelated commits.
    """
    files = [ROOT / "forge.py", ROOT / "lowering.py", ROOT / "db" / "serialise.py",
             ROOT / "db" / "filter_sql.py", ROOT / "db" / "importer.py",
             *sorted((ROOT / "db" / "migrations").glob("*.sql"))]
    h = hashlib.sha256()
    for f in files:
        h.update(f.name.encode() + b"\0" + f.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()[:16]


# --------------------------------------------------------------------------- reading the clone


def _git(cwd: str, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, input=stdin, check=True, encoding="utf-8",
                          stdout=subprocess.PIPE).stdout


def scan_scripts(cardsfolder: str) -> list[tuple[str, str]]:
    """(path relative to cardsfolder, blob sha) of each script, in forge.load_cards() order."""
    paths = [os.path.relpath(os.path.join(root, f), cardsfolder).replace(os.sep, "/")
             for root, _, files in os.walk(cardsfolder) for f in files if f.endswith(".txt")]
    shas: dict[str, str] = {}
    for entry in filter(None, _git(cardsfolder, "ls-files", "-s", "-z").split("\0")):
        meta, _, path = entry.partition("\t")
        shas[path] = meta.split()[1]
    # the index doesn't know about uncommitted edits or untracked files: hash those from disk
    for path in filter(None, _git(cardsfolder, "ls-files", "-m", "-z").split("\0")):
        shas.pop(path, None)
    unhashed = [p for p in paths if p not in shas]
    if unhashed:
        prefix = _git(cardsfolder, "rev-parse", "--show-prefix").strip()    # it reads from the top level
        out = _git(cardsfolder, "hash-object", "--stdin-paths",
                   stdin="".join(f"{prefix}{p}\n" for p in unhashed))
        shas.update(zip(unhashed, out.split(), strict=True))
    return [(p, shas[p]) for p in paths]


def _parse(cardsfolder: str, path: str) -> Card | None:
    with open(os.path.join(cardsfolder, path), encoding="utf-8", errors="replace") as fh:
        return parse_script(fh.read(), path)


# --------------------------------------------------------------------------- rows


def split_types(types: list[str]) -> tuple[list[str], list[str]]:
    """Types line -> (supertypes and card types, subtypes). Subtypes follow the last card type."""
    known = CARD_TYPES | NON_DECK_TYPES
    end = max((i + 1 for i, t in enumerate(types) if t in known), default=len(types))
    return types[:end], types[end:]


def _colors(colors: set[str]) -> list[str]:
    return sorted(colors, key="WUBRG".index)


def _card_row(card_id: int, snapshot_id: int, position: int, legal: bool, src: _Parsed,
              lowered: LoweredCard) -> tuple:
    c = src.card
    types, subtypes = split_types(c.types)
    return (card_id, snapshot_id, position, c.name, src.path, src.sha, c.mana_cost or None, c.mv,
            _colors(c.colors), _colors(c.color_identity), types, subtypes,
            "Legendary" in types and "Creature" in types, legal, c.keywords,
            [h.strip() for h in c.deck_has.split("|") if h.strip()], lowered.unknown,
            Jsonb(raw_to_json(c)))


def _event_row(card_id: int, e: Event, via_listener: int | None, via_use: int | None) -> tuple:
    return (card_id, e.kind, e.who, None if e.amount == -1 else e.amount, e.variable,
            e.subtype or None, via_listener, via_use)


# --------------------------------------------------------------------------- writing


def _ids(conn: psycopg.Connection, table: str, n: int) -> list[int]:
    return [i for (i,) in conn.execute(
        "SELECT nextval(pg_get_serial_sequence(%s, 'id')) FROM generate_series(1, %s)", (table, n))]


def _copy_in(conn: psycopg.Connection, table: str, columns: Sequence[str],
             rows: Iterable[Sequence[Any]]) -> None:
    cols = ", ".join(f'"{c}"' for c in columns)
    with conn.cursor() as cur, cur.copy(f"COPY {table} ({cols}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)


def _insert_parsed(conn: psycopg.Connection, snapshot_id: int,
                   cards: list[tuple[int, bool, _Parsed]]) -> None:
    """Lower and insert (position, in legal pool, script) entries."""
    lowered = [lower_card(src.card) for _, _, src in cards]
    card_ids = _ids(conn, "cards", len(cards))
    listener_ids = iter(_ids(conn, "listeners", sum(len(l.listeners_at) for l in lowered)))
    use_ids = iter(_ids(conn, "uses", sum(len(l.uses) for l in lowered)))
    listeners, uses, modifiers, events = [], [], [], []
    for cid, low in zip(card_ids, lowered):
        for ordinal, l in low.listeners_at.items():
            lid = next(listener_ids)
            tree = filter_tree(l.card_filter)
            cond = condition_to_json(l.condition)
            listeners.append((
                lid, cid, ordinal, l.mode, l.pattern_kind, l.who, l.phase, l.card_filter,
                compile_filter(l.card_filter), Jsonb(tree) if tree else None, l.source_filter,
                Jsonb(cond) if cond else None, Jsonb([to_json(e) for e in l.effects]), l.optional,
                l.limit, l.unless_cost, l.self_only, l.counter_type or None, l.combat_only,
                l.text or None))
            events += [_event_row(cid, e, lid, None) for e in l.effects]
        for ordinal, u in enumerate(low.uses):
            uid = next(use_ids)
            uses.append((uid, cid, ordinal, u.label, Jsonb([to_json(e) for e in u.events]),
                         u.repeat, u.extra_mana, u.reliability))
            events += [_event_row(cid, e, None, uid) for e in u.events]
        modifiers += [(cid, ordinal, m.kind, str(m.value), m.source_filter, m.text or None)
                      for ordinal, m in enumerate(low.modifiers)]
    _copy_in(conn, "cards", CARD_COLUMNS,
             (_card_row(cid, snapshot_id, position, legal, src, low)
              for cid, (position, legal, src), low in zip(card_ids, cards, lowered)))
    _copy_in(conn, "listeners", LISTENER_COLUMNS, listeners)
    _copy_in(conn, "uses", USE_COLUMNS, uses)
    _copy_in(conn, "modifiers", MODIFIER_COLUMNS, modifiers)
    _copy_in(conn, "event_index", EVENT_COLUMNS, events)


def _copy_stored(conn: psycopg.Connection, snapshot_id: int,
                 cards: list[tuple[int, bool, _Stored]]) -> None:
    """Copy unchanged cards and their lowered rows from the previous snapshot."""
    conn.execute("""CREATE TEMP TABLE reused (old_id int PRIMARY KEY, new_id int NOT NULL,
                      position int NOT NULL, legal boolean NOT NULL) ON COMMIT DROP""")
    _copy_in(conn, "reused", ("old_id", "new_id", "position", "legal"),
             ((old.id, new_id, position, legal) for new_id, (position, legal, old)
              in zip(_ids(conn, "cards", len(cards)), cards)))
    conn.execute("ANALYZE reused")

    replaced = {"id": "r.new_id", "snapshot_id": str(int(snapshot_id)), "position": "r.position",
                "in_legal_pool": "r.legal"}
    conn.execute(f"""INSERT INTO cards ({', '.join(CARD_COLUMNS)})
                     SELECT {', '.join(replaced.get(c, 'c.' + c) for c in CARD_COLUMNS)}
                     FROM cards c JOIN reused r ON r.old_id = c.id""")
    for table, columns in (("listeners", LISTENER_COLUMNS), ("uses", USE_COLUMNS),
                           ("modifiers", MODIFIER_COLUMNS)):
        same = ", ".join(f'"{c}"' for c in columns if c not in ("id", "card_id"))
        conn.execute(f"""INSERT INTO {table} (card_id, {same})
                         SELECT r.new_id, {same} FROM {table} t JOIN reused r ON r.old_id = t.card_id""")
    conn.execute("ANALYZE listeners, uses")
    # events point at listeners and uses: find the copies by (card, ordinal)
    for table, via in (("listeners", "via_listener"), ("uses", "via_use")):
        conn.execute(f"""
            INSERT INTO event_index (card_id, kind, who, amount, variable, subtype, {via})
            SELECT r.new_id, e.kind, e.who, e.amount, e.variable, e.subtype, new.id
            FROM event_index e
            JOIN reused r ON r.old_id = e.card_id
            JOIN {table} old ON old.id = e.{via}
            JOIN {table} new ON new.card_id = r.new_id AND new.ordinal = old.ordinal""")


def import_forge(conn: psycopg.Connection, forge_res: str, full: bool = False) -> ImportResult:
    """Bring the database up to date with a Forge clone, in one transaction."""
    cardsfolder = os.path.join(forge_res, "cardsfolder")
    commit = _git(cardsfolder, "rev-parse", "HEAD").strip()
    version = engine_version()
    scripts = scan_scripts(cardsfolder)
    legal_names = legal_pool(os.path.join(forge_res, "editions"))

    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        latest = conn.execute("SELECT id, forge_commit, engine_version FROM snapshots "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        stored: dict[str, _Stored] = {}
        if latest and latest[2] == version and not full:
            stored = {path: _Stored(*rest) for path, *rest in conn.execute(
                "SELECT script_path, id, name, script_sha, position, in_legal_pool "
                "FROM cards WHERE snapshot_id = %s", (latest[0],))}

        # keyed by name like load_cards(): a later script with the same name wins, in the first's place
        found: dict[str, _Stored | _Parsed] = {}
        for path, sha in scripts:
            old = stored.get(path)
            if old and old.sha == sha:
                found[old.name] = old
            elif card := _parse(cardsfolder, path):
                found[card.name] = _Parsed(path, sha, card)

        parsed, reused = [], []
        for position, (name, src) in enumerate(found.items()):
            entry = (position, name in legal_names, src)
            (parsed if isinstance(src, _Parsed) else reused).append(entry)
        removed = len({s.name for s in stored.values()} - found.keys())

        if (stored and latest[1] == commit and not parsed and len(reused) == len(stored)
                and all((o.position, o.legal) == (pos, legal) for pos, legal, o in reused)):
            return ImportResult(latest[0], False, 0, len(reused), 0)

        snapshot_id = conn.execute(
            "INSERT INTO snapshots (forge_commit, engine_version) VALUES (%s, %s) RETURNING id",
            (commit, version)).fetchone()[0]
        if reused:
            _copy_stored(conn, snapshot_id, reused)
        _insert_parsed(conn, snapshot_id, parsed)
        conn.execute("""
            UPDATE snapshots SET (card_count, fully_lowered) =
              (SELECT count(*), count(*) FILTER (WHERE unknown_nodes = '{}') FROM cards
               WHERE snapshot_id = %(id)s AND in_legal_pool AND NOT types && %(non_deck)s)
            WHERE id = %(id)s""", {"id": snapshot_id, "non_deck": sorted(NON_DECK_TYPES)})
        conn.execute("ANALYZE cards, listeners, uses, modifiers, event_index")
    return ImportResult(snapshot_id, True, len(parsed), len(reused), removed)


def main() -> None:
    ap = argparse.ArgumentParser(description="Import Forge cards into PostgreSQL.")
    ap.add_argument("--forge", required=True, help="path to forge-gui/res in the Forge clone")
    ap.add_argument("--full", action="store_true", help="re-import every card")
    a = ap.parse_args()
    start = time.perf_counter()
    with connect() as conn:
        migrate(conn)
        r = import_forge(conn, a.forge, a.full)
        total, full = conn.execute("SELECT card_count, fully_lowered FROM snapshots WHERE id = %s",
                                   (r.snapshot_id,)).fetchone()
    state = "created" if r.created else "already up to date"
    print(f"Snapshot {r.snapshot_id} {state} in {time.perf_counter() - start:.1f} s: "
          f"{r.parsed:,} cards parsed, {r.copied:,} unchanged, {r.removed:,} removed")
    if total:
        print(f"Fully lowered: {full:,} of {total:,} legal cards ({full / total:.1%})")


if __name__ == "__main__":
    main()
