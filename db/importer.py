"""Bring the database up to date with a Forge clone.

usage: python -m db.importer --forge vendor/forge/forge-gui/res [--full]

Each import writes a complete new snapshot in one transaction. Scripts whose content hash is in the
latest snapshot are not parsed again: their rows are copied inside the database. When the code that
shapes the rows changes, nothing is reused.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import batched
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from db.database import Database
from db.forge_clone import ForgeClone, Script
from db.models import Base, CardPlacement, CardRecord, Snapshot, StoredCard
from forge import Card
from lowering import LoweredCard

ROOT = Path(__file__).resolve().parent.parent
ROW_SOURCES = ("forge.py", "lowering.py", "db/*.py", "db/migrations/*.sql")
DEFAULT_BATCH_SIZE = 2000        # cards inserted per flush; bounds memory use


@dataclass(frozen=True)
class ParsedCard:
    """A card whose script is new or changed."""
    card: Card
    script: Script


@dataclass
class ImportPlan:
    """What a new snapshot will contain, split by how each card gets there."""
    parsed: list[tuple[ParsedCard, CardPlacement]]
    reused: list[tuple[StoredCard, CardPlacement]]
    removed: int                 # cards of the previous snapshot that are gone

    @property
    def changes_nothing(self) -> bool:
        """True if the previous snapshot already has exactly these cards in these places."""
        if self.parsed or self.removed:
            return False
        for stored, placement in self.reused:
            if stored.position != placement.position:
                return False
            if stored.in_legal_pool != placement.in_legal_pool:
                return False
        return True


@dataclass(frozen=True)
class ImportResult:
    """What an import did. `created` is False when the latest snapshot was still current."""
    snapshot_id: int
    created: bool
    parsed: int
    reused: int
    removed: int
    card_count: int
    fully_lowered: int


class Importer:
    """Imports one Forge clone into one database."""

    def __init__(self, database: Database, clone: ForgeClone, *, engine_version: str | None = None,
                 batch_size: int = DEFAULT_BATCH_SIZE) -> None:
        self.database = database
        self.clone = clone
        self.engine_version = engine_version or self.current_engine_version()
        self.batch_size = batch_size

    @staticmethod
    def current_engine_version() -> str:
        """Hash of the code that decides what the rows contain.

        Unlike a git commit, it notices uncommitted edits and ignores unrelated commits.
        """
        digest = hashlib.sha256()
        for pattern in ROW_SOURCES:
            for path in sorted(ROOT.glob(pattern)):
                content = path.read_bytes().replace(b"\r\n", b"\n")
                digest.update(path.name.encode() + b"\0" + content + b"\0")
        return digest.hexdigest()

    def run(self, full: bool = False) -> ImportResult:
        """Import the clone; with `full`, parse every script again."""
        commit = self.clone.commit()
        with self.database.session() as session, session.begin():
            self.database.lock(session, "import")
            previous = Snapshot.find_latest(session)
            reusable = previous is not None and previous.engine_version == self.engine_version
            if full or not reusable:
                previous = None

            plan = self._plan(previous)
            if previous is not None and previous.forge_commit == commit and plan.changes_nothing:
                return self._result(previous, plan, created=False)

            snapshot = Snapshot(forge_commit=commit, engine_version=self.engine_version)
            session.add(snapshot)
            session.flush()
            snapshot.copy_cards({stored.id: placement for stored, placement in plan.reused})
            for batch in batched(plan.parsed, self.batch_size):
                snapshot.add_cards(self._records(batch))
            snapshot.update_counts()
            self._analyze(session)
            return self._result(snapshot, plan, created=True)

    def _plan(self, previous: Snapshot | None) -> ImportPlan:
        stored_by_path: dict[str, StoredCard] = {}
        if previous is not None:
            for stored in previous.stored_cards():
                stored_by_path[stored.script.path] = stored

        # Keyed by name like forge.load_cards: a later script of the same name replaces the
        # earlier one but keeps its place.
        found: dict[str, StoredCard | ParsedCard] = {}
        for script in self.clone.scripts():
            stored = stored_by_path.get(script.path)
            if stored is not None and stored.script == script:
                found[stored.name] = stored
                continue
            card = self.clone.parse(script)
            if card is not None:
                found[card.name] = ParsedCard(card, script)

        legal_names = self.clone.legal_names()
        plan = ImportPlan(parsed=[], reused=[], removed=0)
        for position, (name, source) in enumerate(found.items()):
            placement = CardPlacement(position, name in legal_names)
            if isinstance(source, ParsedCard):
                plan.parsed.append((source, placement))
            else:
                plan.reused.append((source, placement))
        for stored in stored_by_path.values():
            if stored.name not in found:
                plan.removed += 1
        return plan

    @staticmethod
    def _records(batch: tuple[tuple[ParsedCard, CardPlacement], ...]) -> Iterator[CardRecord]:
        for parsed, placement in batch:
            lowered = LoweredCard.from_card(parsed.card)
            yield CardRecord.from_lowered(lowered, parsed.script, placement)

    @staticmethod
    def _analyze(session: Session) -> None:
        """Refresh the planner's statistics, which a bulk load leaves out of date."""
        for table in Base.metadata.sorted_tables:
            session.execute(text(f"ANALYZE {table.name}"))

    @staticmethod
    def _result(snapshot: Snapshot, plan: ImportPlan, created: bool) -> ImportResult:
        return ImportResult(
            snapshot_id=snapshot.id,
            created=created,
            parsed=len(plan.parsed),
            reused=len(plan.reused),
            removed=plan.removed,
            card_count=snapshot.card_count or 0,
            fully_lowered=snapshot.fully_lowered or 0)


def main() -> None:
    parser = argparse.ArgumentParser(description="Import Forge cards into PostgreSQL.")
    default_forge = os.environ.get("FORGE_RES")
    parser.add_argument("--forge", default=default_forge, required=default_forge is None,
                        help="path to forge-gui/res in the Forge clone (default: $FORGE_RES)")
    parser.add_argument("--full", action="store_true", help="parse every script again")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                        help="cards inserted at a time")
    arguments = parser.parse_args()

    start = time.perf_counter()
    database = Database.from_environment()
    database.migrate()
    importer = Importer(database, ForgeClone(arguments.forge), batch_size=arguments.batch_size)
    result = importer.run(full=arguments.full)
    elapsed = time.perf_counter() - start

    state = "created" if result.created else "already up to date"
    print(f"Snapshot {result.snapshot_id} {state} in {elapsed:.1f} s: {result.parsed:,} cards parsed, "
          f"{result.reused:,} unchanged, {result.removed:,} removed")
    if result.card_count:
        share = result.fully_lowered / result.card_count
        print(f"Fully lowered: {result.fully_lowered:,} of {result.card_count:,} legal cards ({share:.1%})")


if __name__ == "__main__":
    main()
