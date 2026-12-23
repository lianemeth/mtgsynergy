"""Parse Forge card scripts into a light, semantics-free structure.

A script is a set of `Key:value` lines. Abilities, triggers, statics and
replacements are `|`-separated `Param$ value` lists; `SVar:` lines hold named
sub-abilities and variables that other lines reference by name
(`Execute$`, `SubAbility$`, `ReplaceWith$`).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

CARD_TYPES = {"Artifact", "Battle", "Creature", "Enchantment", "Instant", "Kindred",
              "Land", "Planeswalker", "Sorcery", "Tribal"}
NON_DECK_TYPES = {"Scheme", "Plane", "Phenomenon", "Vanguard", "Conspiracy", "Dungeon",
                  "Attraction", "Contraption", "Emblem"}
COLOR_LETTERS = set("WUBRG")
REBALANCED_PREFIX = "A-"          # Forge's name prefix for Arena's digital-only rebalanced cards


def params(body: str) -> dict[str, str]:
    """`AB$ DealDamage | Cost$ 8 T | NumDmg$ 4` -> {'AB': 'DealDamage', 'Cost': '8 T', ...}"""
    out = {}
    for part in body.split("|"):
        part = part.strip()
        if "$" not in part:
            continue
        k, _, v = part.partition("$")
        out[k.strip()] = v.strip()
    return out


@dataclass
class Card:
    name: str
    mana_cost: str = ""
    types: list[str] = field(default_factory=list)
    oracle: str = ""
    abilities: list[dict] = field(default_factory=list)     # A: lines
    triggers: list[dict] = field(default_factory=list)      # T: lines
    statics: list[dict] = field(default_factory=list)       # S: lines
    replacements: list[dict] = field(default_factory=list)  # R: lines
    keywords: list[str] = field(default_factory=list)       # K: lines
    svars: dict[str, str] = field(default_factory=dict)
    deck_has: str = ""
    deck_needs: str = ""
    other_faces: str = ""   # mana costs and oracle text of back faces
    path: str = ""

    # ---- derived metadata -------------------------------------------------
    @property
    def card_types(self) -> set[str]:
        return {t for t in self.types if t in CARD_TYPES}

    @property
    def mv(self) -> int:
        if not self.mana_cost or self.mana_cost == "no cost":
            return 0
        total = 0
        for sym in self.mana_cost.split():
            if sym.isdigit():
                total += int(sym)
            elif sym in ("X", "Y", "Z"):
                continue
            elif "/" in sym and sym.split("/")[0].isdigit():   # {2/W}
                total += int(sym.split("/")[0])
            else:
                total += 1
        return total

    @property
    def colors(self) -> set[str]:
        return {c for c in self.mana_cost.replace("/", " ").split() if c in COLOR_LETTERS}

    @property
    def color_identity(self) -> set[str]:
        ident = set(self.colors)
        ident |= {c for c in self.other_faces.replace("/", " ").split() if c in COLOR_LETTERS}
        for sym in re.findall(r"\{([^}]+)\}", self.oracle + self.other_faces):
            ident |= {c for c in sym.split("/") if c in COLOR_LETTERS}
        return ident

    @property
    def is_spell(self) -> bool:
        return bool(self.card_types) and "Land" not in self.card_types

    @property
    def is_deck_card(self) -> bool:
        """False for schemes, planes, dungeons and other cards that never go in a deck."""
        return not set(self.types) & NON_DECK_TYPES

    @property
    def is_rebalanced(self) -> bool:
        return self.name.startswith(REBALANCED_PREFIX)

    @staticmethod
    def works_on_battlefield(trigger: dict[str, str]) -> bool:
        """False for triggers that only work from another zone, such as the command zone."""
        zones = trigger.get("TriggerZones")
        return zones is None or "Battlefield" in zones.split(",")

    def svar_chain(self, name: str | None, depth: int = 0) -> list[dict]:
        """Follow an SVar and its SubAbility$ links into a flat list of effect nodes."""
        if not name or depth > 12 or name not in self.svars:
            return []
        node = params(self.svars[name])
        return [node] + self.svar_chain(node.get("SubAbility"), depth + 1)

    def ability_chain(self, node: dict) -> list[dict]:
        return [node] + self.svar_chain(node.get("SubAbility"))


def parse_script(text: str, path: str = "") -> Card | None:
    c = Card(name="", path=path)
    back_face = False
    for raw in text.splitlines():
        line = raw.strip()
        if line == "ALTERNATE":          # later faces: only their colours count (identity)
            back_face = True
            continue
        if back_face:
            if line.startswith("ManaCost:") or line.startswith("Oracle:"):
                c.other_faces += " " + line.partition(":")[2]
            continue
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        if key == "Name" and not c.name:
            c.name = val.strip()
        elif key == "ManaCost":
            c.mana_cost = val.strip()
        elif key == "Types":
            c.types = val.split()
        elif key == "Oracle":
            c.oracle = val.replace("\\n", "\n")
        elif key == "A":
            c.abilities.append(params(val))
        elif key == "T":
            c.triggers.append(params(val))
        elif key == "S":
            c.statics.append(params(val))
        elif key == "R":
            c.replacements.append(params(val))
        elif key == "K":
            c.keywords.append(val.strip())
        elif key == "SVar":
            name, _, sval = val.partition(":")
            c.svars[name] = sval
        elif key == "DeckHas":
            c.deck_has = val
        elif key == "DeckNeeds":
            c.deck_needs = val
    return c if c.name else None


def load_cards(cardsfolder: str) -> dict[str, Card]:
    cards: dict[str, Card] = {}
    for root, _, files in os.walk(cardsfolder):
        for f in files:
            if f.endswith(".txt"):
                p = os.path.join(root, f)
                with open(p, encoding="utf-8", errors="replace") as fh:
                    card = parse_script(fh.read(), p)
                if card:
                    cards[card.name] = card
    return cards


def legal_pool(editions_dir: str) -> set[str]:
    """Names printed in at least one paper set that isn't a joke or Arena-only set.

    A rough stand-in for Commander legality (no banlist) because Scryfall is
    not reachable from this sandbox.
    """
    bad_types = {"Funny", "Online"}
    names: set[str] = set()
    for f in os.listdir(editions_dir):
        with open(os.path.join(editions_dir, f), encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        m = re.search(r"^Type=(\w+)", text, re.M)
        if not m or m.group(1) in bad_types:
            continue
        in_cards = False
        for line in text.splitlines():
            if line.startswith("["):
                in_cards = line.strip().lower() in ("[cards]", "[borderless]", "[showcase]",
                                                     "[extended art]", "[full art]")
                continue
            if in_cards:
                m2 = re.match(r"^\S+\s+\S+\s+(.+?)(?:\s+@.*)?$", line.strip())
                if m2:
                    names.add(m2.group(1).strip())
    return names
