# MTG synergy engine

A search engine that ranks Magic: The Gathering cards by how strongly they interact with a
given commander. It reads only what the cards say, never how often they are played, so it can
surface unusual combinations that popularity-based sites like EDHREC miss.

This file is the project's working guide for contributors and coding agents. It summarises the
design, the model and the conventions. Keep it current: a change to the model, the scoring or a
convention updates this file in the same pull request.

## Status

The code is a working prototype. It parses all Forge card scripts, lowers the most common
effects into the event model, stores the result in PostgreSQL, ranks candidates for one commander
(from the files or the database), and finds two-card loops. Gap filling, per-effect scores, effect
guards and the search front end are designed but not built yet (see Roadmap).

## Getting started

```bash
# Forge card scripts and set lists: sparse, blobless clone (~170 MB)
git clone --depth 1 --filter=blob:none --sparse https://github.com/Card-Forge/forge.git vendor/forge
git -C vendor/forge sparse-checkout set forge-gui/res/cardsfolder forge-gui/res/editions

# Rank partners for a commander
python main.py "Y'shtola, Night's Blessed" --forge vendor/forge/forge-gui/res --top 40 --json results.json

# Or import once into PostgreSQL and rank from there (needs DATABASE_URL)
pip install -r requirements.txt
python -m db.importer --forge vendor/forge/forge-gui/res
python main.py "Y'shtola, Night's Blessed" --db --top 40

# Tests: tests/unit needs nothing; tests/integration is skipped without FORGE_RES and DATABASE_URL
FORGE_RES=vendor/forge/forge-gui/res python -m pytest -q
```

Or work in containers (PostgreSQL 18, Alpine with Python 3.15, repo mounted at `/app`):
`docker compose up -d --build`, then `docker compose exec dev bash`. Needs `.env.dev`; see README.
Its `DATABASE_CONNECTION` is used when `DATABASE_URL` is not set.

A full run takes a few seconds. The first run on a cold disk is slower because it reads about
35,000 small files; on Windows, antivirus scanning makes this much worse.

## Principles and decisions

- **No rules engine.** A typed event model plus a bounded propagator covers the interactions the
  project cares about. Full game simulation is reserved for re-ranking a short list, later.
- **Python only.** Python 3.12+, PostgreSQL for stored pipeline stages and indexes. Don't move to
  Java to use Forge as a library: Forge's effect semantics live in executable Java code, so Java
  would only replace the small parsing step, not the lowering. 
- **Every score is explainable.** Keep the links and factors behind a score, never only the number.
- **Popularity never enters the synergy score.** Novelty is a separate re-ranking.
- **Infinite combos are reported separately**, never added to the synergy score.
- **Licence:** GPL-3.0 for the code, derived data and any deployed website. Card data comes from
  Forge's card scripts, which are GPL-3.0. The project is non-commercial.

## Scope

- Seeds are commanders only (legendary creatures), one at a time.
- Candidates are Commander-legal cards in the seed's colour identity.
- Pairwise links, plus chains of up to three steps.
- Out of scope for now: Backgrounds and planeswalker commanders, deck-level optimisation, combat,
  priority, layers, replacement-effect ordering, power or win-rate prediction.

## Pipeline

1. **Parse** Forge scripts (`A:`, `T:`, `S:`, `R:`, `K:`, `SVar`) into trees, following
   `Execute$` and `SubAbility$`. No semantics yet.
2. **Lower** each node into the event model through the lowering table. Nodes with no entry are
   logged as unknown; that log measures coverage.
3. **Expand keywords** (`K:` lines) into listeners or macros. *(planned)*
4. **Join metadata**: mana value, colour identity, types, legality. Production will use Scryfall
   bulk data; the prototype approximates legality from Forge's `editions/` set lists (paper sets,
   excluding joke and Arena-only sets, no banlist).
5. **Fill gaps** for cards with unknown nodes: LLM output under a strict schema, checked against
   Forge's `DeckHas` / `DeckNeeds` hints and flagged as lower confidence. *(planned)*
6. **Index** event kind to producers and to listeners, so matching never scans all pairs. *(planned)*

## Database

`db/` stores the output of steps 1, 2 and 4 so later stages don't re-parse the scripts. `main.py
--db` reads the latest snapshot and must give the same ranking and loops as a file run.

- **Models** (`db/models.py`, SQLAlchemy): `Snapshot` has the queries; `CardRecord`,
  `ListenerRecord`, `UseRecord`, `ModifierRecord` and `EventRecord` map one table each and convert
  themselves (`from_...` / `to_...`). Records stay inside `db/`: callers get `LoweredCard` and
  `Dataset` objects, and the domain modules don't import `db`.
- **Schema**: plain SQL in `db/migrations/`, applied in name order by `Database.migrate` (the
  importer runs it too). Never edit an applied migration; add the next number and update the model.
  `test_schema.py` fails when the two differ.
- **Snapshots**: one per import, in one transaction, each with its own full copy of the rows. If
  nothing changed, the latest snapshot is kept. Old snapshots are never pruned (about 75 MB each).
- **Incremental**: scripts are compared by git blob sha (uncommitted edits are hashed from disk).
  Changed ones are parsed; the rest are copied inside the database. `engine_version` is a hash of
  the files in `ROW_SOURCES` (`db/importer.py`); when it changes, everything is parsed again.
- **Coverage**: `card_count` and `fully_lowered` cover the legal pool without non-deck types, not
  every row in `cards`.
- **Order matters**: `cards.position` is the `load_cards()` directory-walk order, which breaks ties
  between equal scores. It can differ between file systems.
- **Filters** (`db/filters.py`): `CardFilter.condition` may accept more cards than `card_matches`,
  never fewer: always check with `matches` as well. Colour filters use `cards.colors` (mana cost),
  not `color_identity`. Ranking loads the whole pool without a filter, because cards can link to
  the seed without matching its cast filter and specificity is measured over the pool.
- A new field on `Event`, `Listener`, `Use`, `Modifier` or `Card` needs a place in its record's
  conversions and, if it is a column, a migration.

## The card model

"Lowering" is meant in the compiler sense: translating Forge's high-level vocabulary
(198 effect APIs, 139 trigger modes, 243 keywords, with meaning mostly in Java) into about a
dozen primitive events that the propagator understands.

- **Event**: `kind` (Cast, Damage, LoseLife, GainLife, Draw, Discard, Dies, Mill, PutCounter,
  Token, Signal, Phase), `who` (you / opp / any), `amount` (fixed, player-chosen X, or inherited
  "that much"), the card involved, `subtype` (e.g. counter type), and a probability `p` for
  branches the card can't guarantee.
- **Listener**: a trigger. It has a pattern, an optional `condition` checked when the trigger goes
  on the stack (e.g. "if a player lost 4 or more life this turn"), and effects. It also records
  whether it is optional, a per-turn limit, a payment, and whether it only watches its own card.
- **Effect guards** *(planned)*: a condition checked when the effect resolves, which can read a
  per-turn counter scoped to the listener itself. Example: Ms. Bumbleflower draws 2 only on the
  ability's second resolution in a turn (`Count$ResolvedThisTurn` in Forge).
- **Use**: one way a card does something (cast it, activate an ability, one of its triggers),
  with its cost events, effect events, repeatability and mana.
- **Modifier**: a static that changes other events (extra end step, damage doubling,
  "triggers an additional time"). Modifiers are scored as amplifiers.

Two hierarchies, kept separate:

- **Macros (has-parts)**: a composite effect expands into primitives, e.g.
  `Connive -> Draw 1, Discard 1, PutCounter(+1/+1) if nonland (p~0.6), Signal(Connives)`.
  `Signal` keeps the named event so "whenever a creature connives" still matches.
- **Taxonomy (is-a)**: damage to a player is a LoseLife; paying life is a LoseLife; discard is a
  move from hand to graveyard; destroy, sacrifice and lethal damage lead to Dies.

## Synergy algorithms

1. **Direct matching in both directions**: the seed's listeners against candidates' producers,
   and the seed's producers against candidates' listeners ("fed by seed").
2. **Partial contribution** to numeric conditions: fulfilment = min(1, amount / threshold).
3. **Bounded propagation**: for each candidate, play one use with the seed and the candidate's
   listeners on the battlefield. Queue events, update per-turn counters, fire matching listeners,
   then run a synthetic end step. This finds chains such as: a spell makes the seed gain 2 life,
   a candidate turns that into 2 life lost by an opponent, and the total reaches the seed's
   4-life threshold.
4. **Typical turn** (`turn.py`): the smallest turn in which each of the seed's battlefield triggers
   goes off, derived from those triggers. Step triggers fire on their step. If the model can't
   express a trigger's cause (attacking, sacrificing), its effects are assumed to happen once. Any
   other silent trigger gets an opener, the smallest event it waits for; for a cast trigger that is
   the most common kind of spell in the pool that passes its filter. Fed-by-seed links, amplifiers
   and "started by the seed" all use this turn. Openers come from the rest of the deck, so they
   never count as the seed's output.
5. **Amplifiers**: score a modifier as the change in the seed's payoff over that turn. If a
   condition isn't met (e.g. 4 life lost), a second turn repeats the openers as often as the
   threshold needs, and the two are averaged.
6. **Shared triggers**: a candidate that rewards casting the same spells gets a weak link, scaled by
   the share of the seed's qualifying spells in the pool that trigger it too.
7. **Loops (two-card combo checker)**: every event carries the chain of listener firings that
   caused it, each with a signature (listener, event kind, player, amount). When the last p firings
   of one chain repeat three times, it is a loop (p <= 8, but the depth cap below allows 4); equal
   firings side by side are not. Of equally short loops, the one hardest to stop is reported. Then
   measure the counter change per cycle and set growing counters to infinity. Classification:
   `infinite` (all triggers mandatory), `optional` (a "may" lets you
   stop), `bounded` (a per-turn limit, an "unless" payment or a cost each cycle). The outcome comes
   from the per-cycle change: opponents lose, infinite life, draw your library. Candidates come from
   2-cycles in the listener graph (A's effect triggers B, B's triggers A) and are confirmed by
   propagation, first with the seed's typical turn as the starter. Step caps (depth 12, 96 events)
   remain only as a safety net; hitting one sets `capped`.

Later: three-card chains and three-card loops, from a breadth-limited walk of the link graph.

## Scoring (synergy quotient, SQ)

    link = payoff x fulfilment x reliability x repeatability x specificity x castability
    SQ   = sum(link_i * 0.6^(i-1)), links sorted high to low, same kind and target merged first

- **Payoff**: value of what the listener does (drawing a card is worth more than gaining life).
- **Reliability**: probability the branch happens; player-chosen X is discounted.
- **Repeatability**: one-shot spell, activated ability, trigger or static.
- **Specificity**: IDF over candidates, log(N / count) / log(N) for that link pattern, so links
  thousands of cards share count for little.
- **Castability**: 1 / (1 + 0.12 * max(0, MV - 3)).
- **Per-effect scores** *(planned)*: besides the overall SQ, one score per seed effect (each
  listener and producer), same formula over that effect's links only. Plain cards that only match
  a broad trigger (any 3-mana sorcery for a "cast a spell with MV 3 or more" commander) appear in
  that effect's list and stay out of the overall SQ.
- All weights are hand-set until tuned against the labelled evaluation set. Don't tune a weight to
  fix one card's rank; record the case for evaluation instead.

## Evaluation

- Commander Spellbook combos: recall of partner cards in the top 100 per seed; loop outcomes map
  onto its outcome terms ("infinite lifegain", "infinite life loss").
- About 300 hand-labelled pairs over 10 commanders: precision at 20, rank correlation.
- Agreement with Forge's `DeckHas` / `DeckNeeds` hints as a lowering sanity check.
- Human review of the top 20 low-popularity picks per seed; more than about 20% nonsense means a
  factor is wrong.
- Coverage (share of cards with no unknown nodes), tracked per Forge commit.

## Working on the code

Layout:

    forge.py       script parser, Card metadata (MV, colour identity), approximate legal pool
    lowering.py    Event, Listener, Use, Modifier; card_matches(); the lowering tables; LoweredCard
    dataset.py     Dataset (seed, pool, coverage): the input of one run, whatever its source
    turn.py        TypicalTurn: what a commander does on an ordinary turn, from its own triggers
    engine.py      run() propagator with loop detection, link builders, synergy_quotient()
    combos.py      loop candidates from the listener graph, confirmed by propagation
    main.py        CLI: coverage report, ranking, loops, traces
    db/models.py       mapped classes, their conversions and the snapshot queries
    db/filters.py      CardFilter: Forge card filters as SQL conditions
    db/forge_clone.py  ForgeClone: lists, hashes and parses the scripts of a clone
    db/importer.py     Importer and its CLI
    db/database.py     Database: engine, sessions, migrations (db/migrate.py is the CLI)
    tests/unit/         small invented cards, no database or Forge clone
    tests/integration/  real cards and databases, in temporary schemas
    docker-compose.yml  dev environment: Postgres and a Python container

Conventions:

- Type hints everywhere; dataclasses for the model; keep modules small and functions pure where
  possible.
- Behaviour that belongs to a class is a method on it, not a function beside it.
- Write explicit code. Use a comprehension only when it is trivial: one source, at most one short
  condition, no nesting.
- Comments and docstrings describe the models and the architecture, not the next line.
- No special cases for a card, a commander or its numbers. Defaults are named constants or options;
  anything that depends on the seed is derived from the seed.
- Every unit has unit tests with invented cards; integration tests cover the database and Forge.
- Copy events with `dataclasses.replace`, never by calling the constructor field by field: that
  silently drops fields added later.
- Every lowering change comes with a test that lowers two or three real card scripts and asserts
  the exact events.

Procedures live in `.claude/skills/`:

- `add-lowering-entry`: add or fix a translation for a Forge effect, trigger mode, keyword or cost.
- `explain-card-ranking`: explain why a card ranks where it does, or why it is missing.
- `ranking-regression-check`: compare rankings and loops before and after a change; run it before
  merging any change to lowering, matching, propagation or scoring.

Reference results for Y'shtola, Night's Blessed (smoke test after changing scoring or lowering):
Vito, Thorn of the Dusk Rose #1, Sanguine Bond #3, Staff of Compleation #4, Y'shtola Rhul #16,
Griselbrand #26. Loops: 21 (18 infinite, 3 bounded), including Vito + Exquisite Blood and
Sanguine Bond + Exquisite Blood. Add reference results for more commanders as the panel grows.

## Forge facts

- Scripts: `forge-gui/res/cardsfolder/<letter>/<name>.txt`; sets: `forge-gui/res/editions/`;
  effect classes: `forge-game/src/main/java/forge/game/ability/effects/`. Pin a Forge commit per
  release and diff its API and trigger lists to find new entries.
- 48 effect classes fire triggers from Java; others call shared routines that fire `Drawn`,
  `Discarded` and similar. Scripts never show these side effects.
- `ChangeZone` is overloaded: `Origin$` / `Destination$` decide enters, dies, bounce, exile, tutor.
- `Effect` and `DelayedTrigger` wrap other triggers and statics: recurse into them.
- Costs are events: `PayLife<X>`, `Discard<...>`, `Sac<...>`.
- Amounts: `Count$xPaid` is player-chosen X; `TriggerCount$...Amount` / `Triggered...Amount`
  means "that much" and inherits the triggering event's amount.
- Per-ability counters: `Count$ResolvedThisTurn` with `ConditionCheckSVar` / `ConditionSVarCompare`.
- `ALTERNATE` separates card faces. Only the front face's abilities are modelled so far; back faces
  count for colour identity.
- Forge's AI hints: `DeckHas` (~7.6k cards), `DeckHints`, `DeckNeeds`, `SVar:BuffedBy`.
- Coverage by table size: the top 20 APIs and trigger modes cover 67% of cards, 40 cover 83%,
  60 cover 90%, 100 cover 97%.

## Known pitfalls

- Unknown filter properties match optimistically for candidates, but must fail (strict mode) when
  the seed itself has to satisfy a filter, e.g. as a damage source. Otherwise effects restricted
  to sources the parser can't check flood the results: Kuja's "Wizards you control" damage bonus
  was assumed to apply to Y'shtola (a Cat Warlock) and ranked in her top 10.
- `CombatDamage$ True` triggers are never fed by noncombat damage.
- Damage listeners whose `ValidTarget$` is a card, not a player, aren't tracked yet.
- Counts that can't be evaluated statically default to 1; player-chosen X defaults to 4 with a
  0.7 reliability discount.
- Sub-effect conditions (`ConditionCheckSVar` on an SVar) are ignored until guards are built, so
  guarded effects are over-credited.
- Counter triggers need the counter type (`CounterType$`) and whether they watch their own card
  (`ValidCard$ Card.Self`). Without both, the loop checker reports false infinite combos.
- "Another creature" on counter triggers isn't modelled, so a card can seem to trigger itself:
  Wildwood Scourge and Botanical Brawler are reported as infinite loops by themselves.
- A commander whose triggers have no lowered effect has an empty typical turn, and its candidates
  can only come from direct matches. The CLI prints the turn; check it first when a list is empty.
- `Number$ N` ("your second card each turn") and `CounterAmount$` ("the tenth counter") mean the
  trigger fires once: model it with `limit=1`.

## Roadmap

1. **Lowering table** to about 60 entries (next: `Attacks`, non-self `ChangesZone`), keywords as
   macros, costs, nested `Effect`. Gate: 90% of cards lowered.
2. **Matching engine** on Postgres indexes, propagator for any seed, effect guards, two-way
   matching. Gate: Commander Spellbook partners recalled.
3. **Scoring and evaluation**: labelled set, weight tuning, per-effect scores, novelty review.
   Gate: agreed precision at 20.
4. **Gap fill and search**: LLM gap filling with a review queue; search API and UI with a novelty
   slider.

Later: three-card chains and loops, whole-deck scoring, Forge simulation to re-rank the top 50.
