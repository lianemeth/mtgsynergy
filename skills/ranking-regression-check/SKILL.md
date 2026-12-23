---
name: ranking-regression-check
description: Compare rankings and loops before and after a code change across a fixed panel of commanders, and explain every significant move. Use before merging any change to lowering, matching, propagation or scoring.
---

# Ranking regression check

## Seed panel

Use the commanders listed in `eval/seeds.txt`, one per line. If the file doesn't exist, use
Y'shtola, Night's Blessed plus three to five commanders with different mechanics (for example a
sacrifice payoff, a +1/+1 counter commander, a discard commander, a landfall commander), and
suggest saving the list to `eval/seeds.txt`.

## 1. Produce before and after

- Check out the base revision (or stash the change) and run every seed with `--json` into
  `eval/before/<seed>.json`. The loops go to `<seed>_combos.json` beside it.
- Return to the change and run again into `eval/after/`.
- Use the same Forge commit for both runs and say which one.

## 2. Diff

For each seed:

- Cards that entered or left the top 40.
- Cards that moved 10 or more places within the top 100.
- Spearman rank correlation of the top 200.
- Changes in link-pattern frequencies (printed in the run output).
- Loops added or removed, and loops whose kind or outcome changed.
- Coverage before and after.

## 3. Smoke tests

Check that the reference results in CLAUDE.md still hold, and that
`python -m pytest -q` passes. If a reference result fails, stop and explain why before
anything else.

## 4. Explain every significant move

For each entry, exit, large move or loop change, say in one line why it happened and whether it is
an improvement, a regression or neutral. Use the explain-card-ranking skill for anything unclear.

## Report

A table per seed (card, rank before, rank after, reason, verdict), the loop changes, the
correlation and coverage change, and a one-line verdict: safe to merge, or what to fix first.
If the change is intended to move results, update the reference results in CLAUDE.md in the
same change.
