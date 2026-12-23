-- One import of the Forge scripts. Each snapshot owns a full copy of its rows.
CREATE TABLE snapshots (
  id             serial PRIMARY KEY,
  forge_commit   text NOT NULL,          -- git rev-parse HEAD of the Forge clone
  engine_version text NOT NULL,          -- hash of the code that shapes the rows (importer.engine_version)
  created_at     timestamptz NOT NULL DEFAULT now(),
  card_count     int,                    -- cards coverage is measured over: legal pool, deck card types
  fully_lowered  int                     -- of those, cards with no unknown nodes
);

CREATE TABLE cards (
  id             serial PRIMARY KEY,
  snapshot_id    int NOT NULL REFERENCES snapshots(id),
  position       int NOT NULL,           -- order in forge.load_cards(); breaks ties in rankings
  name           text NOT NULL,
  script_path    text NOT NULL,          -- relative to cardsfolder
  script_sha     text NOT NULL,          -- git blob sha, for incremental updates
  mana_cost      text,
  mv             int NOT NULL,
  colors         char(1)[] NOT NULL,     -- from the mana cost; what colour filters test
  color_identity char(1)[] NOT NULL,     -- e.g. {W,U,B}
  types          text[] NOT NULL,        -- card types and supertypes: {Legendary,Creature}
  subtypes       text[] NOT NULL,        -- {Cat,Warlock}
  is_commander   boolean NOT NULL,       -- legendary creature (scope: commanders only)
  in_legal_pool  boolean NOT NULL,       -- forge.legal_pool() approximation
  keywords       text[] NOT NULL,
  deck_has       text[] NOT NULL,        -- from DeckHas:, split on |
  unknown_nodes  text[] NOT NULL,        -- unlowered APIs / "T:<Mode>", one per occurrence
  raw            jsonb NOT NULL,         -- the other forge.Card fields: abilities, triggers, svars, ...
  UNIQUE (snapshot_id, name)
);

CREATE TABLE listeners (                 -- one row per lowered trigger
  id            serial PRIMARY KEY,
  card_id       int NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  ordinal       int NOT NULL,            -- index of the T: line on the card
  forge_mode    text NOT NULL,
  pattern_kind  text NOT NULL,           -- Cast, Phase, GainLife, LoseLife, Damage, Draw, ...
  who           text,                    -- you / opp / any / NULL
  phase         text,
  filter_src    text,                    -- original Forge filter string
  filter_sql    text,                    -- predicate over cards columns, never stricter; see filter_sql.py
  filter_tree   jsonb,                   -- full parsed filter
  source_filter text,
  condition     jsonb,                   -- {"counter":"max_life_lost","op":">=","value":4}
  effects       jsonb NOT NULL,          -- list of serialised Events
  optional      boolean NOT NULL,
  "limit"       int,
  unless_cost   boolean NOT NULL,
  self_only     boolean NOT NULL,
  counter_type  text,
  combat_only   boolean NOT NULL,
  description   text,
  UNIQUE (card_id, ordinal)
);

CREATE TABLE uses (                      -- lowering.uses_of(): cast / activate / trigger
  id          serial PRIMARY KEY,
  card_id     int NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  ordinal     int NOT NULL,              -- position in uses_of()
  label       text NOT NULL,
  events      jsonb NOT NULL,            -- cost + effect events, in order
  repeat      double precision NOT NULL, -- double precision: 0.6 must come back as 0.6
  extra_mana  int NOT NULL,
  reliability double precision NOT NULL,
  UNIQUE (card_id, ordinal)
);

CREATE TABLE modifiers (                 -- lowering.modifiers_of()
  id            serial PRIMARY KEY,
  card_id       int NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  ordinal       int NOT NULL,            -- position in modifiers_of()
  kind          text NOT NULL,           -- ExtraPhase / DamageAdd / DamageMult
  value         text NOT NULL,
  source_filter text,
  description   text,
  UNIQUE (card_id, ordinal)
);

CREATE TABLE event_index (               -- what each card can make happen
  card_id      int NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  kind         text NOT NULL,
  who          text,
  amount       real,                     -- NULL for "that much" (-1 in code)
  variable     boolean NOT NULL,
  subtype      text,
  via_listener int REFERENCES listeners(id) ON DELETE CASCADE,
  via_use      int REFERENCES uses(id) ON DELETE CASCADE,
  CHECK (num_nonnulls(via_listener, via_use) = 1)
);

CREATE INDEX ON cards (snapshot_id) WHERE in_legal_pool;
CREATE INDEX ON cards USING gin (color_identity);
CREATE INDEX ON listeners (pattern_kind);
CREATE INDEX ON event_index (kind, who);
-- Without these, deleting cards scans event_index once per listener and use.
CREATE INDEX ON event_index (card_id);
CREATE INDEX ON event_index (via_listener);
CREATE INDEX ON event_index (via_use);
