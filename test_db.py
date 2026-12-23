"""Database import tests. Run: python -m pytest test_db.py -q

Need DATABASE_URL (or DATABASE_CONNECTION) and the Forge sparse clone (FORGE_RES). Everything runs
in temporary schemas that are dropped afterwards, so existing snapshots are left alone.
"""
import os
import re
import shutil
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("psycopg")
if not (os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_CONNECTION")):
    pytest.skip("DATABASE_URL is not set", allow_module_level=True)

import db.importer
from dataset import from_files
from db import connect
from db.filter_sql import compile_filter
from db.importer import import_forge, split_types
from db.loader import load_dataset, load_named, load_pool
from db.migrate import migrate
from db.serialise import from_json, to_json
from forge import Card, load_cards
from lowering import Event, card_matches, lower_card

FORGE_RES = os.environ.get("FORGE_RES", "/home/claude/vendor/forge/forge-gui/res")
SEED = "Y'shtola, Night's Blessed"
SAMPLE = ["y/yshtola_nights_blessed", "v/vito_thorn_of_the_dusk_rose", "e/exquisite_blood",
          "s/sanguine_bond", "t/toxic_deluge", "t/torbran_thane_of_red_fell", "l/lightning_bolt"]


@contextmanager
def temporary_schema():
    schema = f"test_{uuid.uuid4().hex}"
    with connect() as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            migrate(conn)
            yield conn
        finally:
            conn.execute("SET client_min_messages = warning")
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture(scope="module")
def full():
    """A database holding the whole Forge clone."""
    with temporary_schema() as conn:
        yield conn, import_forge(conn, FORGE_RES).snapshot_id


@pytest.fixture
def conn():
    with temporary_schema() as c:
        yield c


@pytest.fixture
def clone(tmp_path):
    """A small Forge clone with a few real cards, all of them legal."""
    res = tmp_path / "res"
    names = []
    for script in SAMPLE:
        dst = res / "cardsfolder" / f"{script}.txt"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(Path(FORGE_RES, "cardsfolder", f"{script}.txt"), dst)
        names.append(re.search(r"^Name:(.+)$", dst.read_text(encoding="utf-8"), re.M).group(1).strip())
    (res / "editions").mkdir()
    (res / "editions" / "Test.txt").write_text(
        "[metadata]\nType=Expansion\n\n[cards]\n" + "".join(f"{i} R {n}\n" for i, n in enumerate(names, 1)),
        encoding="utf-8")
    git(res, "init", "-q")
    commit(res)
    return res


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True)


def commit(res):
    git(res, "add", "-A")
    git(res, "commit", "-q", "-m", "scripts")


def rows_by_card(conn, snapshot_id):
    """Every stored value per card, except generated ids."""
    out = {}
    for name, row in conn.execute("SELECT name, to_jsonb(c) - '{id,snapshot_id}'::text[] FROM cards c "
                                  "WHERE snapshot_id = %s", (snapshot_id,)):
        out[name] = {"cards": row}
    content = "to_jsonb(t) - '{id,card_id,via_listener,via_use}'::text[]"
    for table in ("listeners", "uses", "modifiers", "event_index"):
        for name, rows in conn.execute(f"""
                SELECT c.name, jsonb_agg({content} || jsonb_build_object('listener', l.ordinal, 'use', u.ordinal)
                                         ORDER BY l.ordinal, u.ordinal, {content})
                FROM {table} t JOIN cards c ON c.id = t.card_id
                LEFT JOIN listeners l ON l.id = (to_jsonb(t)->>'via_listener')::int
                                     AND l.card_id = t.card_id
                LEFT JOIN uses u ON u.id = (to_jsonb(t)->>'via_use')::int AND u.card_id = t.card_id
                WHERE c.snapshot_id = %s GROUP BY c.name""", (snapshot_id,)):
            out[name][table] = rows
    return out


# --------------------------------------------------------------------------- serialising


def test_event_json_covers_every_field():
    card = Card("Some Card")
    e = Event("PutCounter", "opp", -1.0, True, card, "on self", 0.6, "P1P1")
    back = from_json(to_json(e), {card.name: card})
    assert back == e and back.card is card
    assert set(to_json(e)) == (set(Event.__dataclass_fields__) - {"card"}) | {"card_name"}


def test_split_types():
    assert split_types(["Legendary", "Creature", "Cat", "Warlock"]) == (["Legendary", "Creature"],
                                                                         ["Cat", "Warlock"])
    assert split_types(["Stickers"]) == (["Stickers"], [])


# --------------------------------------------------------------------------- whole clone


def test_database_run_has_the_same_input_as_the_file_run(full):
    """Equal cards, listeners, uses and modifiers in equal order, so equal rankings and loops."""
    conn, _ = full
    names = ["Toxic Deluge", "Black Lotus", "No Such Card"]
    files, stored = from_files(FORGE_RES, SEED, names), load_dataset(SEED, names, conn)
    file_cards = {id(l.card): l.card for l in [files.seed, *files.pool, *files.named.values()]}
    for card in file_cards.values():                 # the database keeps the path within cardsfolder
        card.path = os.path.relpath(card.path, FORGE_RES + "/cardsfolder")
    assert stored.seed == files.seed
    assert [l.card.name for l in stored.pool] == [l.card.name for l in files.pool]
    assert not [a.card.name for a, b in zip(stored.pool, files.pool) if a != b]
    assert {n: stored.named[n] for n in stored.named if n != SEED} == files.named
    assert stored.coverage == files.coverage
    assert list(stored.coverage.unknown) == list(files.coverage.unknown)     # ties print in this order


def test_events_point_at_the_loaded_card(full):
    conn, snapshot = full
    low = load_named(conn, snapshot, ["Toxic Deluge"])["Toxic Deluge"]
    assert low.uses[0].events[0].card is low.card


def test_filter_sql_is_never_stricter_than_card_matches(full):
    conn, snapshot = full
    specs = set()
    for path in Path(FORGE_RES, "cardsfolder").rglob("*.txt"):
        specs |= {s.strip() for s in re.findall(r"ValidCard\$([^|\n]+)",
                                                path.read_text(encoding="utf-8", errors="replace"))}
    assert len(specs) > 500

    # both sides only look at types, mana value and colours: one card per combination is enough
    conn.execute("""CREATE TEMP TABLE profiles AS
                    SELECT DISTINCT ON (types, mv, colors) name, types, mv, colors
                    FROM cards WHERE snapshot_id = %s""", (snapshot,))
    cards = load_cards(FORGE_RES + "/cardsfolder")
    sample = [cards[n] for (n,) in conn.execute("SELECT name FROM profiles")]
    accepted: dict[str, set[str]] = {}
    compiled = 0
    for spec in specs:
        sql = compile_filter(spec)
        if sql is None:
            continue                                # no restriction at all
        compiled += 1
        if sql not in accepted:
            accepted[sql] = {n for (n,) in conn.execute(f"SELECT name FROM profiles WHERE {sql}")}
        missed = [c.name for c in sample if c.name not in accepted[sql] and card_matches(spec, c)]
        assert not missed, f"{spec} -> {sql} drops {missed[:5]}"
    assert compiled > 100


@pytest.mark.parametrize("spec, sql", [
    ("Card.nonCreature+cmcGE3", "NOT 'Creature' = ANY(types) AND mv >= 3"),
    ("Instant,Sorcery", "('Instant' = ANY(types)) OR ('Sorcery' = ANY(types))"),
    ("Creature.Red+YouCtrl", "'Creature' = ANY(types) AND 'R' = ANY(colors)"),
    ("Creature,Card.IsCommander", None),            # the second alternative accepts anything
    ("Card.YouCtrl", None),
    (None, None)])
def test_compile_filter(spec, sql):
    assert compile_filter(spec) == sql


def test_load_pool_with_a_card_filter(full):
    conn, snapshot = full
    spec = "Card.nonCreature+cmcGE3"
    everything = load_pool(snapshot, "WUB", conn=conn)
    assert load_pool(snapshot, "WUB", spec, conn) == [l for l in everything if card_matches(spec, l.card)]


# --------------------------------------------------------------------------- incremental import


def test_only_the_changed_card_changes(conn, clone):
    first = import_forge(conn, str(clone))
    assert (first.created, first.parsed, first.copied) == (True, len(SAMPLE), 0)
    again = import_forge(conn, str(clone))
    assert (again.created, again.snapshot_id, again.parsed) == (False, first.snapshot_id, 0)

    script = clone / "cardsfolder" / "l" / "lightning_bolt.txt"
    script.write_text(script.read_text(encoding="utf-8").replace("NumDmg$ 3", "NumDmg$ 4"), encoding="utf-8")
    second = import_forge(conn, str(clone))          # not committed yet: still noticed
    assert (second.created, second.parsed, second.copied) == (True, 1, len(SAMPLE) - 1)

    before, after = (rows_by_card(conn, r.snapshot_id) for r in (first, second))
    assert {n for n in before if before[n] != after[n]} == {"Lightning Bolt"}
    bolt = load_named(conn, second.snapshot_id, ["Lightning Bolt"])["Lightning Bolt"]
    assert bolt.uses[0].events[1].amount == 4
    assert bolt == lower_card(bolt.card)


def test_added_and_removed_scripts(conn, clone):
    first = import_forge(conn, str(clone))
    (clone / "cardsfolder" / "t" / "toxic_deluge.txt").unlink()
    shutil.copy(Path(FORGE_RES, "cardsfolder", "g", "griselbrand.txt"), clone / "cardsfolder" / "g_new.txt")
    commit(clone)
    second = import_forge(conn, str(clone))
    assert (second.parsed, second.copied, second.removed) == (1, len(SAMPLE) - 1, 1)
    names = [set(rows_by_card(conn, r.snapshot_id)) for r in (first, second)]
    assert names[0] - names[1] == {"Toxic Deluge"} and names[1] - names[0] == {"Griselbrand"}


def test_new_engine_version_reimports_everything(conn, clone, monkeypatch):
    import_forge(conn, str(clone))
    monkeypatch.setattr(db.importer, "engine_version", lambda: "changed")
    assert import_forge(conn, str(clone)).parsed == len(SAMPLE)


def test_failed_import_leaves_no_snapshot(conn, clone, monkeypatch):
    first = import_forge(conn, str(clone))

    def fail(*_):
        raise RuntimeError("boom")
    script = clone / "cardsfolder" / "l" / "lightning_bolt.txt"
    script.write_text(script.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    monkeypatch.setattr(db.importer, "_insert_parsed", fail)
    with pytest.raises(RuntimeError):
        import_forge(conn, str(clone))
    assert conn.execute("SELECT id FROM snapshots").fetchall() == [(first.snapshot_id,)]
    assert conn.execute("SELECT count(*) FROM cards").fetchone()[0] == len(SAMPLE)
