"""The database schema as mapped classes.

    Snapshot 1--* CardRecord 1--* ListenerRecord
                             1--* UseRecord
                             1--* ModifierRecord
                             1--* EventRecord *--1 ListenerRecord or UseRecord

A snapshot is one complete import and owns a full copy of its cards, so any question about it is
answered by filtering on the snapshot alone. A card record holds the parsed script. Its listeners,
uses and modifiers hold what lowering made of that script. Event records repeat the events found in
listeners and uses, one per row, as an index of what each card can make happen.

Every record converts itself: `from_...` builds it from a domain object, `to_...` gives an equal
domain object back. The SQL files in `migrations/` create the tables; these classes only describe
them, and a test compares the two.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import (CHAR, ColumnElement, Double, REAL, ForeignKey, Integer, Select, Text, and_,
                        cast, func, insert, inspect, select)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP
from sqlalchemy.orm import (DeclarativeBase, Mapped, Session, aliased, mapped_column, object_session,
                            relationship, selectinload)

from dataset import Coverage, Dataset
from db.filters import CardFilter
from db.forge_clone import Script
from forge import CARD_TYPES, NON_DECK_TYPES, REBALANCED_PREFIX, Card
from lowering import INHERITED_AMOUNT, Event, Listener, LoweredCard, Modifier, Use


class SnapshotNotFound(LookupError):
    """The database holds no import yet."""


class Base(DeclarativeBase):
    type_annotation_map = {
        str: Text,
        float: Double,
        list[str]: ARRAY(Text),
        dict[str, Any]: JSONB(none_as_null=True),
        list[dict[str, Any]]: JSONB,
    }


@dataclass(frozen=True)
class StoredCard:
    """What an import needs to know about a card of an earlier snapshot to reuse it."""
    id: int
    name: str
    script: Script
    position: int
    in_legal_pool: bool


@dataclass(frozen=True)
class CardPlacement:
    """The properties of a card that depend on the whole clone, not on its own script."""
    position: int                # order in the clone; breaks ties between equal scores
    in_legal_pool: bool


class Snapshot(Base):
    """One import of a Forge clone, and the entry point for reading it back."""
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    forge_commit: Mapped[str]
    engine_version: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=func.now())
    card_count: Mapped[int | None]           # cards that count for coverage
    fully_lowered: Mapped[int | None]        # of those, the ones without unknown nodes

    @classmethod
    def find_latest(cls, session: Session) -> Snapshot | None:
        return session.scalar(select(cls).order_by(cls.id.desc()).limit(1))

    @classmethod
    def latest(cls, session: Session) -> Snapshot:
        """The latest snapshot; raises SnapshotNotFound on an empty or unmigrated database."""
        snapshot = None
        if inspect(session.connection()).has_table(cls.__tablename__):
            snapshot = cls.find_latest(session)
        if snapshot is None:
            raise SnapshotNotFound("The database has no snapshot; run python -m db.importer first.")
        return snapshot

    # ---- reading

    def dataset(self, seed_name: str, names: Iterable[str] = ()) -> Dataset:
        """The database counterpart of `Dataset.from_files`."""
        requested = set(names)
        found = self.named({seed_name, *requested})
        if seed_name not in found:
            raise LookupError(f"Snapshot {self.id} has no card named {seed_name!r}")
        seed = found[seed_name]

        pool: list[LoweredCard] = []
        for lowered in self.candidates(seed.card.color_identity):
            if lowered.card.name != seed_name:
                pool.append(lowered)
        named = {name: lowered for name, lowered in found.items() if name in requested}
        return Dataset(seed, pool, named, self.coverage())

    def candidates(self, color_identity: Iterable[str],
                   card_filter: CardFilter | None = None) -> list[LoweredCard]:
        """Legal cards within a colour identity, in tie-break order, optionally filtered.

        Ranking needs all of them: a card can link to a seed without passing its cast filter, and
        specificity is measured over the whole pool.
        """
        query = self._cards().where(
            CardRecord.is_legal_deck_card(),
            CardRecord.color_identity.contained_by(sorted(color_identity)),
            ~CardRecord.name.startswith(REBALANCED_PREFIX, autoescape=True))
        if card_filter is None:
            return self._load(query)

        condition = card_filter.condition(CardRecord)
        if condition is not None:
            query = query.where(condition)
        matching: list[LoweredCard] = []
        for lowered in self._load(query):
            if card_filter.matches(lowered.card):
                matching.append(lowered)
        return matching

    def named(self, names: Collection[str]) -> dict[str, LoweredCard]:
        """Cards by name, legal or not. Names the snapshot doesn't have are left out."""
        query = self._cards().where(CardRecord.name.in_(names))
        return {lowered.card.name: lowered for lowered in self._load(query)}

    def coverage(self) -> Coverage:
        coverage = Coverage(self.card_count or 0, self.fully_lowered or 0)
        query = (select(CardRecord.unknown_nodes)
                 .where(CardRecord.snapshot_id == self.id, CardRecord.is_legal_deck_card(),
                        ~CardRecord.is_fully_lowered())
                 .order_by(CardRecord.position))
        for nodes in self.session.scalars(query):
            coverage.unknown.update(nodes)
        return coverage

    def stored_cards(self) -> list[StoredCard]:
        query = (select(CardRecord.id, CardRecord.name, CardRecord.script_path, CardRecord.script_sha,
                        CardRecord.position, CardRecord.in_legal_pool)
                 .where(CardRecord.snapshot_id == self.id))
        stored: list[StoredCard] = []
        for card_id, name, path, sha, position, legal in self.session.execute(query):
            stored.append(StoredCard(card_id, name, Script(path, sha), position, legal))
        return stored

    # ---- writing

    def add_cards(self, records: Iterable[CardRecord]) -> None:
        """Insert new cards with everything below them."""
        for record in records:
            record.snapshot_id = self.id
            self.session.add(record)
        self.session.flush()

    def copy_cards(self, placements: dict[int, CardPlacement]) -> None:
        """Copy cards of an earlier snapshot, given by id, inside the database."""
        if not placements:
            return
        CardRecord.copy_to(self, placements)
        for model in (ListenerRecord, UseRecord, ModifierRecord, EventRecord):
            model.copy_to(self, placements)

    def update_counts(self) -> None:
        """Store the coverage numbers once all cards are in."""
        query = (select(func.count(), func.count().filter(CardRecord.is_fully_lowered()))
                 .where(CardRecord.snapshot_id == self.id, CardRecord.is_legal_deck_card()))
        self.card_count, self.fully_lowered = self.session.execute(query).one()
        self.session.flush()

    # ---- helpers

    @property
    def session(self) -> Session:
        session = object_session(self)
        if session is None:
            raise RuntimeError("The snapshot is not attached to a session.")
        return session

    def _cards(self) -> Select[tuple[CardRecord]]:
        return select(CardRecord).where(CardRecord.snapshot_id == self.id)

    def _load(self, query: Select[tuple[CardRecord]]) -> list[LoweredCard]:
        query = query.order_by(CardRecord.position).options(
            selectinload(CardRecord.listeners),
            selectinload(CardRecord.uses),
            selectinload(CardRecord.modifiers))
        return [record.to_lowered() for record in self.session.scalars(query)]


class CardRecord(Base):
    """A parsed card script with its derived metadata.

    Columns are what queries filter on. `raw` keeps the remaining `forge.Card` fields, so the card
    can be rebuilt exactly.
    """
    __tablename__ = "cards"

    RAW_FIELDS: ClassVar[tuple[str, ...]] = (
        "abilities", "triggers", "statics", "replacements", "svars",
        "oracle", "other_faces", "deck_has", "deck_needs")

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id"))
    position: Mapped[int]                    # order in the clone; breaks ties between equal scores
    name: Mapped[str]
    script_path: Mapped[str]                 # relative to cardsfolder
    script_sha: Mapped[str]                  # git blob sha
    mana_cost: Mapped[str | None]
    mv: Mapped[int]
    colors: Mapped[list[str]] = mapped_column(ARRAY(CHAR(1)))            # from the mana cost
    color_identity: Mapped[list[str]] = mapped_column(ARRAY(CHAR(1)))    # also from rules text
    types: Mapped[list[str]]                 # supertypes and card types
    subtypes: Mapped[list[str]]
    is_commander: Mapped[bool]
    in_legal_pool: Mapped[bool]
    keywords: Mapped[list[str]]
    deck_has: Mapped[list[str]]              # Forge's deck-building hints
    unknown_nodes: Mapped[list[str]]         # what lowering didn't understand, one per occurrence
    raw: Mapped[dict[str, Any]]

    # Lazy loading is off: loading a pool card by card would issue thousands of queries.
    listeners: Mapped[list[ListenerRecord]] = relationship(
        back_populates="card", order_by="ListenerRecord.ordinal", lazy="raise_on_sql",
        cascade="all, delete-orphan", passive_deletes=True)
    uses: Mapped[list[UseRecord]] = relationship(
        back_populates="card", order_by="UseRecord.ordinal", lazy="raise_on_sql",
        cascade="all, delete-orphan", passive_deletes=True)
    modifiers: Mapped[list[ModifierRecord]] = relationship(
        back_populates="card", order_by="ModifierRecord.ordinal", lazy="raise_on_sql",
        cascade="all, delete-orphan", passive_deletes=True)
    events: Mapped[list[EventRecord]] = relationship(
        back_populates="card", lazy="raise_on_sql",
        cascade="all, delete-orphan", passive_deletes=True)

    # ---- conditions for queries

    @classmethod
    def is_legal_deck_card(cls) -> ColumnElement[bool]:
        """The cards coverage is measured over. Candidates for a seed are a subset."""
        return and_(cls.in_legal_pool, ~cls.types.overlap(sorted(NON_DECK_TYPES)))

    @classmethod
    def is_fully_lowered(cls) -> ColumnElement[bool]:
        return func.cardinality(cls.unknown_nodes) == 0

    # ---- conversion

    @classmethod
    def from_lowered(cls, lowered: LoweredCard, script: Script,
                     placement: CardPlacement) -> CardRecord:
        card = lowered.card
        types, subtypes = cls.split_types(card.types)
        record = cls(
            position=placement.position,
            in_legal_pool=placement.in_legal_pool,
            name=card.name,
            script_path=script.path,
            script_sha=script.sha,
            mana_cost=card.mana_cost or None,
            mv=card.mv,
            colors=sorted(card.colors),
            color_identity=sorted(card.color_identity),
            types=types,
            subtypes=subtypes,
            is_commander="Legendary" in types and "Creature" in types,
            keywords=card.keywords,
            deck_has=cls.split_hints(card.deck_has),
            unknown_nodes=lowered.unknown,
            raw={field: getattr(card, field) for field in cls.RAW_FIELDS})
        for index, listener in lowered.listeners_at.items():
            record._add_listener(ListenerRecord.from_listener(listener, index), listener.effects)
        for ordinal, use in enumerate(lowered.uses):
            record._add_use(UseRecord.from_use(use, ordinal), use.events)
        for ordinal, modifier in enumerate(lowered.modifiers):
            record.modifiers.append(ModifierRecord.from_modifier(modifier, ordinal))
        return record

    def _add_listener(self, listener: ListenerRecord, effects: list[Event]) -> None:
        self.listeners.append(listener)
        for event in effects:
            self.events.append(EventRecord.from_event(event, listener=listener))

    def _add_use(self, use: UseRecord, events: list[Event]) -> None:
        self.uses.append(use)
        for event in events:
            self.events.append(EventRecord.from_event(event, use=use))

    def to_card(self) -> Card:
        return Card(name=self.name, mana_cost=self.mana_cost or "", types=self.types + self.subtypes,
                    keywords=self.keywords, path=self.script_path, **self.raw)

    def to_lowered(self) -> LoweredCard:
        """Rebuild the lowered card. Every part refers to the same `Card` object."""
        card = self.to_card()
        listeners_at = {record.ordinal: record.to_listener(card) for record in self.listeners}
        uses = [record.to_use(card) for record in self.uses]
        modifiers = [record.to_modifier(card) for record in self.modifiers]
        return LoweredCard(card, listeners_at, uses, modifiers, self.unknown_nodes)

    @staticmethod
    def split_types(types: list[str]) -> tuple[list[str], list[str]]:
        """Split a type line after its last card type; what follows are subtypes."""
        known_types = CARD_TYPES | NON_DECK_TYPES
        end = len(types)             # no known card type: keep everything together
        for index, word in enumerate(types):
            if word in known_types:
                end = index + 1
        return types[:end], types[end:]

    @staticmethod
    def split_hints(hints: str) -> list[str]:
        stripped = [hint.strip() for hint in hints.split("|")]
        return [hint for hint in stripped if hint]

    # ---- copying between snapshots

    @classmethod
    def copy_to(cls, snapshot: Snapshot, placements: dict[int, CardPlacement]) -> None:
        """Copy cards into a snapshot, giving each its place there."""
        positions = [placement.position for placement in placements.values()]
        legal = [placement.in_legal_pool for placement in placements.values()]
        placed = func.unnest(
            cast(list(placements), ARRAY(Integer)),
            cast(positions, ARRAY(Integer)),
            cast(legal, ARRAY(cls.in_legal_pool.type)),
        ).table_valued("card_id", "position", "in_legal_pool", name="placed").render_derived()
        changed = {"snapshot_id": cast(snapshot.id, Integer), "position": placed.c.position,
                   "in_legal_pool": placed.c.in_legal_pool}

        names: list[str] = []
        values: list[ColumnElement[Any]] = []
        for column in cls.__table__.columns:
            if not column.primary_key:
                names.append(column.name)
                values.append(changed.get(column.name, column))
        rows = select(*values).join_from(cls.__table__, placed, cls.id == placed.c.card_id)
        snapshot.session.execute(insert(cls.__table__).from_select(names, rows))


class CardPart:
    """Shared behaviour of the tables below `cards`."""
    __table__: ClassVar[Any]

    @classmethod
    def copy_to(cls, snapshot: Snapshot, card_ids: Collection[int]) -> None:
        """Copy the rows of the given cards to the same cards, found by name, in a snapshot."""
        old_card, new_card = aliased(CardRecord), aliased(CardRecord)
        names = ["card_id"]
        values: list[ColumnElement[Any]] = [new_card.id]
        for column in cls.__table__.columns:
            if not column.primary_key and column.name != "card_id":
                names.append(column.name)
                values.append(column)
        rows = (select(*values)
                .join_from(cls.__table__, old_card, cls.__table__.c.card_id == old_card.id)
                .join(new_card, and_(new_card.name == old_card.name,
                                     new_card.snapshot_id == snapshot.id))
                .where(old_card.id == func.any(cast(list(card_ids), ARRAY(Integer)))))
        snapshot.session.execute(insert(cls.__table__).from_select(names, rows))


class ListenerRecord(CardPart, Base):
    """A lowered trigger: the event it waits for, its condition and its effects."""
    __tablename__ = "listeners"

    id: Mapped[int] = mapped_column(primary_key=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"))
    ordinal: Mapped[int]                     # index of the trigger on the card
    forge_mode: Mapped[str]
    pattern_kind: Mapped[str]                # event kind it waits for
    who: Mapped[str | None]
    phase: Mapped[str | None]
    filter_src: Mapped[str | None]           # filter on the event's card, as Forge writes it,
    filter_sql: Mapped[str | None]           # as an SQL condition that may accept too much,
    filter_tree: Mapped[dict[str, Any] | None]    # and parsed in full
    source_filter: Mapped[str | None]
    condition: Mapped[dict[str, Any] | None]
    effects: Mapped[list[dict[str, Any]]]
    optional: Mapped[bool]
    limit: Mapped[int | None]
    unless_cost: Mapped[bool]
    self_only: Mapped[bool]
    counter_type: Mapped[str | None]
    combat_only: Mapped[bool]
    description: Mapped[str | None]

    card: Mapped[CardRecord] = relationship(back_populates="listeners", lazy="raise_on_sql")

    @classmethod
    def from_listener(cls, listener: Listener, ordinal: int) -> ListenerRecord:
        card_filter = CardFilter(listener.card_filter)
        condition = None
        if listener.condition is not None:
            counter, threshold = listener.condition
            condition = {"counter": counter, "op": ">=", "value": threshold}
        return cls(
            ordinal=ordinal,
            forge_mode=listener.mode,
            pattern_kind=listener.pattern_kind,
            who=listener.who,
            phase=listener.phase,
            filter_src=listener.card_filter,
            filter_sql=card_filter.sql(CardRecord),
            filter_tree=card_filter.tree(),
            source_filter=listener.source_filter,
            condition=condition,
            effects=[event.to_json() for event in listener.effects],
            optional=listener.optional,
            limit=listener.limit,
            unless_cost=listener.unless_cost,
            self_only=listener.self_only,
            counter_type=listener.counter_type or None,
            combat_only=listener.combat_only,
            description=listener.text or None)

    def to_listener(self, card: Card) -> Listener:
        condition = None
        if self.condition is not None:
            condition = (self.condition["counter"], self.condition["value"])
        cards = {card.name: card}
        return Listener(
            card=card,
            mode=self.forge_mode,
            pattern_kind=self.pattern_kind,
            who=self.who,
            card_filter=self.filter_src,
            source_filter=self.source_filter,
            phase=self.phase,
            condition=condition,
            effects=[Event.from_json(event, cards) for event in self.effects],
            text=self.description or "",
            combat_only=self.combat_only,
            optional=self.optional,
            limit=self.limit,
            unless_cost=self.unless_cost,
            self_only=self.self_only,
            counter_type=self.counter_type or "")


class UseRecord(CardPart, Base):
    """One way a card does something: casting it, activating it, or one of its triggers."""
    __tablename__ = "uses"

    id: Mapped[int] = mapped_column(primary_key=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"))
    ordinal: Mapped[int]
    label: Mapped[str]
    events: Mapped[list[dict[str, Any]]]     # costs, then effects, in order
    repeat: Mapped[float]
    extra_mana: Mapped[int]
    reliability: Mapped[float]

    card: Mapped[CardRecord] = relationship(back_populates="uses", lazy="raise_on_sql")

    @classmethod
    def from_use(cls, use: Use, ordinal: int) -> UseRecord:
        return cls(
            ordinal=ordinal,
            label=use.label,
            events=[event.to_json() for event in use.events],
            repeat=use.repeat,
            extra_mana=use.extra_mana,
            reliability=use.reliability)

    def to_use(self, card: Card) -> Use:
        cards = {card.name: card}
        events = [Event.from_json(event, cards) for event in self.events]
        return Use(card, self.label, events, self.repeat, self.extra_mana, self.reliability)


class ModifierRecord(CardPart, Base):
    """A static that changes other events. Its value is a number or a word, stored as text."""
    __tablename__ = "modifiers"

    id: Mapped[int] = mapped_column(primary_key=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"))
    ordinal: Mapped[int]
    kind: Mapped[str]
    value: Mapped[str]
    source_filter: Mapped[str | None]
    description: Mapped[str | None]

    card: Mapped[CardRecord] = relationship(back_populates="modifiers", lazy="raise_on_sql")

    @classmethod
    def from_modifier(cls, modifier: Modifier, ordinal: int) -> ModifierRecord:
        return cls(
            ordinal=ordinal,
            kind=modifier.kind,
            value=str(modifier.value),
            source_filter=modifier.source_filter,
            description=modifier.text or None)

    def to_modifier(self, card: Card) -> Modifier:
        return Modifier(card, self.kind, self._parsed_value(), self.source_filter,
                        self.description or "")

    def _parsed_value(self) -> int | float | str:
        for number_type in (int, float):
            try:
                return number_type(self.value)
            except ValueError:
                continue
        return self.value


class EventRecord(CardPart, Base):
    """An event a card can make happen, through exactly one of its listeners or uses."""
    __tablename__ = "event_index"

    id: Mapped[int] = mapped_column(primary_key=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"))
    kind: Mapped[str]
    who: Mapped[str | None]
    amount: Mapped[float | None] = mapped_column(REAL)    # NULL: as much as the triggering event
    variable: Mapped[bool]
    subtype: Mapped[str | None]
    via_listener: Mapped[int | None] = mapped_column(ForeignKey("listeners.id", ondelete="CASCADE"))
    via_use: Mapped[int | None] = mapped_column(ForeignKey("uses.id", ondelete="CASCADE"))

    card: Mapped[CardRecord] = relationship(back_populates="events", lazy="raise_on_sql")
    listener: Mapped[ListenerRecord | None] = relationship(lazy="raise_on_sql")
    use: Mapped[UseRecord | None] = relationship(lazy="raise_on_sql")

    @classmethod
    def from_event(cls, event: Event, listener: ListenerRecord | None = None,
                   use: UseRecord | None = None) -> EventRecord:
        return cls(
            kind=event.kind,
            who=event.who,
            amount=None if event.amount == INHERITED_AMOUNT else event.amount,
            variable=event.variable,
            subtype=event.subtype or None,
            listener=listener,
            use=use)

    @classmethod
    def copy_to(cls, snapshot: Snapshot, card_ids: Collection[int]) -> None:
        """Copy events, pointing each at the copy of the listener or use it comes from."""
        cls._copy_via(ListenerRecord, "via_listener", snapshot, card_ids)
        cls._copy_via(UseRecord, "via_use", snapshot, card_ids)

    @classmethod
    def _copy_via(cls, origin: type[ListenerRecord] | type[UseRecord], reference: str,
                  snapshot: Snapshot, card_ids: Collection[int]) -> None:
        old_card, new_card = aliased(CardRecord), aliased(CardRecord)
        old_origin, new_origin = aliased(origin), aliased(origin)
        names = ["card_id", reference]
        values: list[ColumnElement[Any]] = [new_card.id, new_origin.id]
        for column in cls.__table__.columns:
            if not column.primary_key and not column.foreign_keys:
                names.append(column.name)
                values.append(column)
        rows = (select(*values)
                .join_from(cls.__table__, old_origin, cls.__table__.c[reference] == old_origin.id)
                .join(old_card, old_card.id == old_origin.card_id)
                .join(new_card, and_(new_card.name == old_card.name,
                                     new_card.snapshot_id == snapshot.id))
                .join(new_origin, and_(new_origin.card_id == new_card.id,
                                       new_origin.ordinal == old_origin.ordinal))
                .where(old_card.id == func.any(cast(list(card_ids), ARRAY(Integer)))))
        snapshot.session.execute(insert(cls.__table__).from_select(names, rows))
