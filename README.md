# MTG synergy prototype

Ranks synergy partners for a seed card by reading Forge's card scripts,
lowering them into a small event model, and running a bounded propagator.
See the design doc for the model and the scoring.

## Run

    # one-time: sparse clone of Forge's card scripts and set lists (~170 MB)
    git clone --depth 1 --filter=blob:none --sparse https://github.com/Card-Forge/forge.git vendor/forge
    cd vendor/forge && git sparse-checkout set forge-gui/res/cardsfolder forge-gui/res/editions

    python3 main.py "Y'shtola, Night's Blessed" --forge vendor/forge/forge-gui/res --top 40 --json results.json

About 4 seconds for the full pool on a laptop-class CPU.

## Development with Docker

Create `.env.dev` in the repo root (it is gitignored); the values must agree with each other:

    DATABASE_CONNECTION=postgresql://forgedev:<password>@localhost:5432/forgedev
    POSTGRES_USER=forgedev
    POSTGRES_PASSWORD=<password>
    POSTGRES_DB=forgedev

Then:

    docker compose up -d --build     # PostgreSQL 18 and Alpine with Python 3.15
    docker compose exec dev bash     # shell in the container; the repo is mounted at /app
    python -m db.importer --forge vendor/forge/forge-gui/res    # in the container: import the cards
    python main.py "Y'shtola, Night's Blessed" --db             # rank from the database
    docker compose down              # stop; add -v to also delete the database

The same `DATABASE_CONNECTION` works on the host and in the container; `DATABASE_URL` overrides it. If your user id is not
1000, build with `DEV_UID=$(id -u) docker compose up -d --build`.

## Files

- `forge.py`    – script parser, card metadata (MV, colour identity), approximate legal pool from Forge set lists
- `lowering.py` – the lowering tables (with listener limits, optionality, counter types): 21 effect APIs, 66 neutral APIs, 17 trigger modes, cost parsing, filters
- `engine.py`   – propagator (`run`), link builders, synergy quotient
- `turn.py`     – the typical turn of a commander, derived from its own triggers
- `combos.py`   – loop (infinite combo) search: listener-graph 2-cycles, confirmed by propagation
- `dataset.py`  – the lowered seed, candidate pool and coverage for one run
- `db/`         – PostgreSQL storage: SQLAlchemy models, migrations, incremental importer
- `main.py`     – CLI, coverage report, ranking, loops, traces
- `tests/unit/` – unit tests: `python -m pytest tests/unit -q`
- `tests/integration/` – loop, import and schema tests (need `FORGE_RES`, and `DATABASE_URL` or `DATABASE_CONNECTION`)
- `yshtola_run.txt`, `results.json`, `results_combos.json` – output for Y'shtola, Night's Blessed

## Known limits

- Legality is approximate: no banlist, joke and Arena-only sets excluded via Forge set types.
- Only the front face's abilities are modelled; back faces count for colour identity only.
- Attack, block and "enters" triggers of other cards are not lowered yet (about 19% of cards have some unlowered part).
- All weights in `engine.py` are hand-set guesses.

Forge's card scripts are GPL-3.0.
