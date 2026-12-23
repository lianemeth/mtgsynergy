---
name: explain-card-ranking
description: Explain why a card ranks where it does for a commander, or why it is missing, and find the lowering bug or missing rule when the rank looks wrong.
---

# Explain a card's ranking

Use this for questions like "why is X ranked above Y", "why doesn't X show up", or a result that
looks wrong. Read the "Scoring" and "Known pitfalls" sections of CLAUDE.md first.

## 1. Get the numbers

```bash
python main.py "<Commander>" --forge vendor/forge/forge-gui/res --json results.json --show "<Card A>" "<Card B>"
```

If a card is missing, find out why before anything else: not in Forge, outside the legal pool,
outside the colour identity, or no links at all.

## 2. Break the score into factors

For each link of each card, list: kind, target listener, payoff, fulfilment, reliability,
repeatability, specificity, castability, final score and its position in the decay. Put the two
cards side by side in a small table so the deciding factor is obvious.

## 3. Trace the scenario

Run `engine.run()` for the card's relevant use, or the joint scenario for fed-by-seed links, and
print the trace: each event, its depth, which listener it fired, the counters at the end step, and
any loop or safety-cap message.

## 4. Check the lowering against the card

Read the card's Forge script and its oracle text, and compare with the lowered events:

- Missing events: an API in the unknown log, an unlowered trigger mode, an ignored `Condition*`.
- Wrong amounts: X guessed, "that much" not inherited, damage to a card counted as damage to a player.
- Filter mistakes: an unknown property matched optimistically where it should be strict.
- Things the model doesn't capture yet: durability, back faces, combat.

## 5. Conclude

Say which of these it is, in one or two sentences:

- **Correct by design**: the rank follows from the formula as intended.
- **Weight question**: the model is right but a hand-set weight may be off. Name the weight and
  record the case for evaluation; don't tune a weight to fix one card.
- **Lowering bug or missing rule**: name the file and function and propose the fix (use the
  add-lowering-entry skill if it needs a new entry).
