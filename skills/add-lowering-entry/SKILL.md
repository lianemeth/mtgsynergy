---
name: add-lowering-entry
description: Add or fix an entry in the lowering table that translates a Forge effect API, trigger mode, keyword or cost into the event model. Use when coverage reports an unlowered API or mode, or a card is lowered wrongly.
---

# Add or fix a lowering entry

Read the "card model" and "Forge facts" sections of CLAUDE.md first: they define the event
vocabulary, the macro vs taxonomy split, and where Forge keeps scripts and Java classes.
Paths below assume the Forge sparse clone at `vendor/forge`.

## 1. Measure what the entry unlocks

Count the cards that use it, and check the "Most common unlowered" line of the coverage report.

```bash
CARDS=vendor/forge/forge-gui/res/cardsfolder
grep -rlE '(DB|SP|AB)\$ ?<Api>\b' $CARDS | wc -l
grep -rlE '^T:Mode\$ ?<Mode>\b' $CARDS | wc -l
```

Prefer entries that unlock the most cards. Record the count for the pull request.

## 2. Read the Java, not just the scripts

Scripts only name the primitive; its meaning lives in Java:
`forge-game/src/main/java/forge/game/ability/effects/<Api>Effect.java`, triggers in
`forge-game/src/main/java/forge/game/trigger/`. (Add these to the sparse checkout if needed.)
Look for:

- `runTrigger(TriggerType.X)`: a hidden named event. Add `Signal("X")` to the macro.
- Calls to `drawCards`, `discard`, `addCounter`, `loseLife`, `gainLife`, `sacrifice`, `destroy`:
  hidden primitive events. List them in the macro.
- Branches (if nonland, coin flips, choices): give the event a probability `p` and note in a
  comment where the number comes from.
- Which script parameters it reads (`Defined$`, `ValidTgts$`, `NumCards$`, `Origin$`,
  `Destination$`, `CounterType$` ...).

## 3. Read five to ten real scripts that use it

Pick varied cards: a simple one, one with `SubAbility$`, `Defined$` vs `ValidTgts$`, SVar amounts
(`Count$xPaid`, `TriggerCount$...Amount`, `Count$ResolvedThisTurn`), and `Condition*` parameters.
For trigger modes, also check limits (`ActivationLimit$`, `ResolvedLimit$`, `Number$`,
`CounterAmount$`), optionality (`OptionalDecider$`) and payments (`UnlessCost$`, `Cost$`): the loop
checker reports false infinite combos without them.

## 4. Decide: macro, taxonomy edge, or neutral

- Composite effect (Connive, Explore, Loot): a macro expanding into primitives plus a `Signal`.
- Special case of an existing event (paying life is losing life): a taxonomy edge, not a new kind.
- Changes nothing the propagator tracks (Pump, Tap, Animate): add it to the neutral set with a
  one-line reason.
- Add a new event kind only if nothing fits, and update CLAUDE.md in the same change.

## 5. Write the entry and its test

- Implement it in `lowering.py`. Copy events with `dataclasses.replace`.
- Add a test that lowers two or three real card scripts and asserts the exact events
  (kind, who, amount, subtype, p).
- For a trigger mode, test `Listener.matches()` against a positive and a negative event,
  including strict source filters and `CombatDamage$ True`.

## 6. Check the effect on results

- Rerun the coverage report and note the before and after share of fully lowered cards.
- Run the ranking-regression-check skill and explain every card that entered or left the top 40,
  and every new or vanished loop.

## Report

A short summary for the pull request: entry added, cards it covers, coverage before and after,
hidden events found in Java, ranking and loop changes with a verdict on each.
