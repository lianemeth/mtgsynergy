"""Rank synergy partners for a commander.

usage: python main.py "<commander>" [--forge PATH | --db] [--top N] [--json OUT]
                      [--show CARD ...] [--trace CARD ...]

Cards come from Forge's scripts, or with --db from the latest snapshot that
`python -m db.importer` wrote. Both give the same results.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from collections import Counter

from combos import find_combos
from dataset import Dataset
from engine import (links_fed_by_seed, links_for_modifier, links_for_use, run,
                    synergy_quotient)
from lowering import Listener, LoweredCard, card_matches
from turn import TypicalTurn


def load_dataset(arguments: argparse.Namespace) -> Dataset:
    names = [*arguments.show, *arguments.trace]
    if not arguments.db:
        return Dataset.from_files(arguments.forge, arguments.seed, names)

    from db.database import Database          # file runs work without the database packages
    from db.models import Snapshot
    with Database.from_environment().session() as session:
        return Snapshot.latest(session).dataset(arguments.seed, names)


def print_filter_matches(listeners: list[Listener], pool: list[LoweredCard]) -> None:
    """How many candidates pass each of the seed's cast filters: a broad filter says little."""
    for index, listener in enumerate(listeners):
        if not listener.card_filter:
            continue
        matching = 0
        for lowered in pool:
            if lowered.card.is_spell and card_matches(listener.card_filter, lowered.card):
                matching += 1
        print(f"Spells in the pool matching L{index} [{listener.card_filter}]: {matching:,}")


def print_traces(turn: TypicalTurn, lowered: LoweredCard) -> None:
    """Play each use of a card with the seed, and the seed's typical turn with the card in play."""
    for use in lowered.uses:
        print(f"\nTrace: {lowered.card.name}, {use.label}")
        for step in run(turn.seed, turn.listeners, use.events).trace:
            print("  " + step)
    if lowered.listeners or lowered.modifiers:
        print(f"\nTrace: {turn.seed.name}'s typical turn with {lowered.card.name} on the battlefield")
        for step in turn.play(lowered.listeners, lowered.modifiers).trace:
            print("  " + step)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("seed", help="name of the commander to find partners for")
    ap.add_argument("--forge", default=os.environ.get("FORGE_RES"),
                    help="path to forge-gui/res in the Forge clone (default: $FORGE_RES)")
    ap.add_argument("--db", action="store_true",
                    help="read the latest database snapshot instead of parsing Forge files")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--json")
    ap.add_argument("--show", nargs="*", default=[], metavar="CARD", help="print the rank of these cards")
    ap.add_argument("--trace", nargs="*", default=[], metavar="CARD",
                    help="print what these cards do with the seed, step by step")
    a = ap.parse_args()
    if not a.db and not a.forge:
        ap.error("give --forge, set FORGE_RES, or use --db")

    try:
        data = load_dataset(a)
    except LookupError as error:
        raise SystemExit(str(error)) from None
    seed, listeners, pool = data.seed.card, data.seed.listeners, data.pool
    ident = seed.color_identity
    print(f"Seed: {seed.name}  identity={''.join(sorted(ident))}")
    for i, l in enumerate(listeners):
        print(f"  L{i}: {l.mode:<10} waits for {l.pattern_kind}"
              f"{' [' + l.card_filter + ']' if l.card_filter else ''}"
              f"{' if ' + l.condition[0] + ' >= ' + str(l.condition[1]) if l.condition else ''}"
              f" -> {', '.join(map(str, l.effects))}")
    turn = TypicalTurn.of(data.seed, [lowered.card for lowered in pool])
    print(f"Typical turn: {turn}")

    # ---- coverage over the whole legal pool (all colours) -------------------
    cov = data.coverage
    print(f"\nLegal-ish pool: {cov.cards:,} cards; {len(pool):,} in seed identity")
    print(f"Fully lowered by this prototype's table: {cov.share:.1%}")
    print("Most common unlowered APIs/modes:",
          ", ".join(f"{k} {v}" for k, v in cov.unknown.most_common(12)))
    print_filter_matches(listeners, pool)

    # ---- score every candidate ---------------------------------------------
    results = []
    pool_listeners = []
    for lowered in pool:
        c, links = lowered.card, []
        for use in lowered.uses:
            links += links_for_use(seed, listeners, use, c.mv)
        for mod in lowered.modifiers:
            links += links_for_modifier(turn, mod)
        cl = lowered.listeners
        pool_listeners += cl
        links += links_fed_by_seed(turn, cl)
        if links:
            results.append((c, links))

    # specificity: rarer link patterns are worth more (IDF over candidates)
    freq = Counter((l.kind, l.target) for _, ls in results for l in {(x.kind, x.target): x for x in ls}.values())
    n = len(pool)
    for _, ls in results:
        for l in ls:
            l.spec = max(0.05, math.log(n / freq[(l.kind, l.target)]) / math.log(n))
    scored = sorted(((synergy_quotient(ls), c, ls) for c, ls in results), key=lambda r: -r[0])

    print(f"\nCandidates with at least one link: {len(scored):,}")
    print("Link-pattern frequency:", ", ".join(f"{k[0]}:{k[1]} {v}" for k, v in freq.most_common()))
    print(f"\nTop {a.top}:")
    for rank, (sq, c, ls) in enumerate(scored[:a.top], 1):
        best = sorted(ls, key=lambda l: -l.score)[:2]
        print(f"{rank:>3}. {sq:5.2f}  {c.name}  (MV {c.mv})")
        for l in best:
            print(f"          {l.kind:<14} {l.score:4.2f}  {l.why}")

    rank_of = {c.name: (i + 1, sq) for i, (sq, c, _) in enumerate(scored)}
    if a.show:
        print("\nRequested cards:")
    pool_names = {lowered.card.name for lowered in pool}
    for name in a.show:
        rank, sq = rank_of.get(name, ("-", 0))
        note = ""
        if name not in data.named:
            note = "  (not in Forge)"
        elif name not in pool_names:
            note = "  (outside identity/pool)"
        print(f"  {name:<28} rank {rank}  SQ {sq:.2f}{note}")

    for name in a.trace:
        if name in data.named:
            print_traces(turn, data.named[name])
        else:
            print(f"\nTrace: {name} is not in Forge")

    # ---- loops: kept out of the synergy quotient, reported on their own --------
    combos = find_combos(turn, pool_listeners)
    by_kind = Counter(c.loop.kind for c in combos)
    print(f"\nLoops among two pool cards: {len(combos)} "
          f"({', '.join(f'{v} {k}' for k, v in by_kind.items())}); "
          f"{sum(c.started_by_seed for c in combos)} started by {seed.name}'s own turn")
    for c in combos[:a.top]:
        print(f"  {' + '.join(x.name for x in c.cards):<58} {c.loop.kind:<9} {c.loop.outcome}"
              f"{'  [seed starts it]' if c.started_by_seed else ''}")

    if a.json:
        with open(a.json.replace(".json", "_combos.json"), "w") as fh:
            json.dump([{"cards": [x.name for x in c.cards], "kind": c.loop.kind,
                        "outcome": c.loop.outcome, "started_by_seed": c.started_by_seed,
                        "cycle": c.loop.steps, "delta_per_cycle": c.loop.delta} for c in combos],
                      fh, indent=1)
        with open(a.json, "w") as fh:
            json.dump([{"rank": i + 1, "name": c.name, "sq": round(sq, 3), "mv": c.mv,
                        "links": [{"kind": l.kind, "score": round(l.score, 3), "why": l.why} for l in ls]}
                       for i, (sq, c, ls) in enumerate(scored)], fh, indent=1)


if __name__ == "__main__":
    main()
