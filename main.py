"""Rank synergy partners for a seed card using Forge scripts.

usage: python main.py "Y'shtola, Night's Blessed" [--forge PATH] [--top N] [--json OUT]
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter

import lowering
from engine import (links_fed_by_seed, links_for_modifier, links_for_use, run,
                    synergy_quotient)
from combos import find_combos
from forge import NON_DECK_TYPES, legal_pool, load_cards
from lowering import lower_listener, modifiers_of, uses_of


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("seed")
    ap.add_argument("--forge", default="/home/claude/vendor/forge/forge-gui/res")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--json")
    ap.add_argument("--show", nargs="*", default=[])
    a = ap.parse_args()

    cards = load_cards(a.forge + "/cardsfolder")
    pool_names = legal_pool(a.forge + "/editions")
    seed = cards[a.seed]
    ident = seed.color_identity
    pool = [c for n, c in cards.items()
            if n in pool_names and n != seed.name and not n.startswith("A-")
            and not (set(c.types) & NON_DECK_TYPES) and c.color_identity <= ident]

    listeners = [l for t in seed.triggers if (l := lower_listener(seed, t))]
    print(f"Seed: {seed.name}  identity={''.join(sorted(ident))}")
    for i, l in enumerate(listeners):
        print(f"  L{i}: {l.mode:<10} waits for {l.pattern_kind}"
              f"{' [' + l.card_filter + ']' if l.card_filter else ''}"
              f"{' if ' + l.condition[0] + ' >= ' + str(l.condition[1]) if l.condition else ''}"
              f" -> {', '.join(map(str, l.effects))}")

    # ---- coverage over the whole legal pool (all colours) -------------------
    lowering.UNKNOWN_SINK.clear()
    full = [c for n, c in cards.items() if n in pool_names and not (set(c.types) & NON_DECK_TYPES)]
    unknown_cards = 0
    for c in full:
        before = len(lowering.UNKNOWN_SINK)
        uses_of(c)
        for t in c.triggers:
            lower_listener(c, t)
        unknown_cards += len(lowering.UNKNOWN_SINK) > before
    top_unknown = Counter(lowering.UNKNOWN_SINK).most_common(12)
    nc3 = sum(1 for c in full if c.is_spell and "Creature" not in c.card_types and c.mv >= 3)
    print(f"\nLegal-ish pool: {len(full):,} cards; {len(pool):,} in seed identity")
    print(f"Fully lowered by this prototype's table: {1 - unknown_cards / len(full):.1%}")
    print(f"Noncreature spells with MV>=3 in pool: {nc3:,} ({nc3 / len(full):.1%})")
    print("Most common unlowered APIs/modes:", ", ".join(f"{k} {v}" for k, v in top_unknown))

    # ---- score every candidate ---------------------------------------------
    results = []
    pool_listeners = []
    for c in pool:
        links = []
        for use in uses_of(c):
            links += links_for_use(seed, listeners, use, c.mv)
        for mod in modifiers_of(c):
            links += links_for_modifier(seed, listeners, mod)
        cl = [l for t in c.triggers if (l := lower_listener(c, t))]
        pool_listeners += cl
        links += links_fed_by_seed(seed, listeners, cl)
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
    print("\nChecks:")
    for name in ["Toxic Deluge", "Aladdin's Ring", "Y'shtola Rhul", "Sanguine Bond", "Exquisite Blood",
                 "Lightning Bolt", "Sign in Blood", "Torbran, Thane of Red Fell", *a.show]:
        print(f"  {name:<28} rank {rank_of.get(name, ('-', 0))[0]}  SQ {rank_of.get(name, ('-', 0))[1]:.2f}"
              + ("" if name in cards else "  (not in Forge)")
              + ("" if name in {c.name for c in pool} else "  (outside identity/pool)"))

    for name in ["Toxic Deluge", "Y'shtola Rhul"]:
        c = cards[name]
        print(f"\nTrace: {name}")
        if name == "Y'shtola Rhul":
            from engine import _PROBE
            from lowering import Event
            sc = run(seed, listeners, [Event("Cast", "you", 1, card=_PROBE)], modifiers_of(c))
        else:
            sc = run(seed, listeners, uses_of(c)[0].events)
        print("\n".join("  " + t for t in sc.trace))

    # ---- loops: kept out of the synergy quotient, reported on their own --------
    combos = find_combos(seed, listeners, pool_listeners)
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
