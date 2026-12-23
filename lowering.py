"""Lower Forge structure into the event model.

Two hand-written tables do the work:
  * EFFECT_LOWERING: Forge effect API -> primitive events (macros expand here)
  * TRIGGER_LOWERING: Forge trigger mode -> event pattern a listener waits for
Anything not in a table becomes an `unknown` entry, which is how coverage is measured.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from forge import Card, params

END_STEP = "End of Turn"          # Forge's name for the end step
INHERITED_AMOUNT = -1.0           # "that much": the amount of the event that triggered the effect

# --------------------------------------------------------------------------- events


@dataclass
class Event:
    kind: str                     # Cast, Damage, LoseLife, GainLife, Draw, Discard, Dies, Mill,
                                  # PutCounter, Token, Signal, Phase
    who: str = "you"              # player the event happens to: you / opp / any
    amount: float = 1
    variable: bool = False        # amount chosen by the player (X)
    card: Card | None = None      # for Cast: the spell; for Damage: the source
    note: str = ""
    p: float = 1.0                # probability the event really happens
    subtype: str = ""             # e.g. counter type (P1P1, M1M1, ENERGY); "" = unknown

    def __str__(self) -> str:
        amt = "X" if self.variable else (int(self.amount) if self.amount == int(self.amount) else self.amount)
        tgt = f" {self.who}" if self.kind not in ("Cast", "Phase", "Signal") else ""
        what = f" {self.card.name}" if self.kind == "Cast" and self.card else ""
        return f"{self.kind}{what}{tgt} {amt}{' (' + self.note + ')' if self.note else ''}".strip()

    def to_json(self) -> dict[str, Any]:
        """Every field as JSON values; the card is stored by name."""
        return {
            "kind": self.kind,
            "who": self.who,
            "amount": self.amount,
            "variable": self.variable,
            "card_name": self.card.name if self.card is not None else None,
            "note": self.note,
            "p": self.p,
            "subtype": self.subtype,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any], cards: Mapping[str, Card]) -> Event:
        """Rebuild an event, taking its card from `cards`: the propagator compares cards by identity."""
        fields = dict(data)
        card_name = fields.pop("card_name")
        card = cards[card_name] if card_name is not None else None
        return cls(**fields, card=card)


# --------------------------------------------------------------------------- filters

_TYPE_WORDS = {"Instant", "Sorcery", "Creature", "Artifact", "Enchantment", "Planeswalker",
               "Land", "Battle"}
_COLOR_WORDS = {"White": "W", "Blue": "U", "Black": "B", "Red": "R", "Green": "G"}


_ALWAYS = {"YouCtrl", "YouOwn", "Other", "inZoneBattlefield"}


def card_matches(spec: str | None, card: Card, strict: bool = False) -> bool:
    """Evaluate a Forge Valid string such as `Card.nonCreature+cmcGE3` against a card.

    Unknown properties are treated as satisfied (optimistic), so the filter can
    only over-match, never hide a candidate. With strict=True they fail instead;
    that is used when the seed itself must satisfy a filter (as a damage source).
    """
    if not spec:
        return True
    for alt in spec.split(","):
        base, _, props = alt.strip().partition(".")
        ok = True
        if base in _TYPE_WORDS and base not in card.card_types:
            ok = False
        if base == "Permanent" and card.card_types <= {"Instant", "Sorcery"}:
            ok = False
        if base not in _TYPE_WORDS | {"Card", "Permanent", "Spell", ""}:
            ok &= base in card.types or (not strict and base not in ("Emblem",))
        for prop in filter(None, props.split("+")):
            m = re.match(r"cmc(GE|LE|EQ|GT|LT)(\d+)$", prop)
            if m:
                op, n = m.group(1), int(m.group(2))
                ok &= {"GE": card.mv >= n, "LE": card.mv <= n, "EQ": card.mv == n,
                       "GT": card.mv > n, "LT": card.mv < n}[op]
            elif prop.startswith("non") and prop[3:] in _TYPE_WORDS:
                ok &= prop[3:] not in card.card_types
            elif prop in _TYPE_WORDS:
                ok &= prop in card.card_types
            elif prop.endswith("Source") and prop[:-6] in _COLOR_WORDS:
                ok &= _COLOR_WORDS[prop[:-6]] in card.colors
            elif prop in _COLOR_WORDS:
                ok &= _COLOR_WORDS[prop] in card.colors
            elif prop == "Self":
                ok = False            # "this card" never means another card
            elif prop in _ALWAYS:
                pass
            elif prop[:1].isupper() and prop in card.types:
                pass
            elif strict:
                ok = False
        if ok:
            return True
    return False


def player_of(spec: str | None) -> str | None:
    """Map Forge player specs to you / opp / any."""
    if not spec:
        return None
    s = spec.replace("Player.", "").replace("Valid ", "")
    if "Opponent" in s or "Opp" in s or "Enemy" in s:
        return "opp"
    if s in ("You", "Player.You") or s.startswith("You"):
        return "you"
    if "Any" in s or "Player" in s or "Targeted" in s or "Defined" in s:
        return "any"
    return None


# --------------------------------------------------------------------------- amounts


def amount_of(card: Card, raw: str | None, default: float = 1) -> tuple[float, bool]:
    """Resolve NumDmg$ / LifeAmount$ / NumCards$: (value, is_variable)."""
    if raw is None:
        return default, False
    if raw.lstrip("-").isdigit():
        return float(raw), False
    sv = card.svars.get(raw, "")
    m = re.match(r"Number\$(\d+)", sv)
    if m:
        return float(m.group(1)), False
    if ("Triggered" in sv or "TriggerCount$" in sv) and "Amount" in sv:
        return INHERITED_AMOUNT, False
    if "xPaid" in sv:
        return 4.0, True          # X chosen by the player: assume it can reach 4
    return 1.0, True              # a count we can't evaluate statically: assume 1


# --------------------------------------------------------------------------- effect lowering

_unknown_nodes: ContextVar[list[str] | None] = ContextVar("unknown_nodes", default=None)


@contextmanager
def collect_unknown() -> Iterator[list[str]]:
    """Collect the unlowered APIs and `T:<Mode>`s met inside the block, one entry per occurrence."""
    nodes: list[str] = []
    token = _unknown_nodes.set(nodes)
    try:
        yield nodes
    finally:
        _unknown_nodes.reset(token)


def _note_unknown(node: str) -> None:
    nodes = _unknown_nodes.get()
    if nodes is not None:
        nodes.append(node)


# APIs that move no game resources the propagator tracks; lowering them to nothing is correct
NEUTRAL = {"Cleanup", "Pump", "PumpAll", "Animate", "AnimateAll", "Tap", "Untap", "TapAll",
           "UntapAll", "Effect", "StoreSVar", "Debuff", "Charm", "GenericChoice", "Mana",
           "ChooseCard", "ChooseType", "ChooseColor", "ChoosePlayer", "Reveal", "RevealHand",
           "PeekAndReveal", "Attach", "Protection", "ProtectionAll", "AlterLife", "Shuffle",
           "Play", "Counter", "Clone", "Regenerate", "Fight", "MustBlock", "Goad",
           "GainControl", "ExchangeControl", "BecomesBlocked", "SetState", "Repeat",
           "RepeatEach", "ChooseNumber", "Pump", "Phases", "ControlGain", "TwoPiles",
           "ChangeTargets", "CopySpellAbility", "DelayedTrigger", "ImmediateTrigger",
           "AddTurn", "Seek", "Venture", "Learn", "Investigate", "Amass", "Manifest",
           "Proliferate", "RollDice", "FlipACoin", "Vote", "Explore", "Dig", "DigUntil",
           "Scry", "Surveil", "RearrangeTopOfLibrary", "ChangeZoneAll"}


def lower_effect(card: Card, node: dict) -> list[Event]:
    api = node.get("DB") or node.get("SP") or node.get("AB") or ""
    tgt = player_of(node.get("ValidTgts")) or player_of(node.get("Defined"))
    if api == "DealDamage":
        amt, var = amount_of(card, node.get("NumDmg"))
        if tgt is None and node.get("Defined") and not node.get("ValidTgts"):
            return []                # damage to a card (often itself), not a player
        who = tgt or "any"
        if node.get("ValidTgts", "").startswith(("Creature", "Planeswalker")) and "Player" not in node.get("ValidTgts", "") and "Any" not in node.get("ValidTgts", ""):
            return []                # damage to creatures only: no life lost
        return [Event("Damage", "opp" if who == "any" else who, amt, var, card)]
    if api in ("DamageAll", "EachDamage"):
        amt, var = amount_of(card, node.get("NumDmg"))
        who = player_of(node.get("ValidPlayers"))
        if who is None:
            return []
        evs = [Event("Damage", "opp", amt, var, card, "each")]
        if who == "any":
            evs.append(Event("Damage", "you", amt, var, card))
        return evs
    if api == "LoseLife":
        amt, var = amount_of(card, node.get("LifeAmount"))
        return [Event("LoseLife", tgt or "opp", amt, var)]
    if api == "GainLife":
        amt, var = amount_of(card, node.get("LifeAmount"))
        return [Event("GainLife", "you", amt, var)]
    if api == "Draw":
        amt, var = amount_of(card, node.get("NumCards"))
        return [Event("Draw", tgt if tgt == "opp" else "you", amt, var)]
    if api in ("Discard",):
        amt, var = amount_of(card, node.get("NumCards"))
        return [Event("Discard", tgt or "you", amt, var)]
    if api == "Connive":                                        # macro: see design doc
        return [Event("Draw", "you", 1, note="connive"),
                Event("Discard", "you", 1, note="connive"),
                Event("PutCounter", "you", 1, note="connive, if nonland", p=0.6, subtype="P1P1"),
                Event("Signal", "you", 1, note="Connives")]
    if api == "Loot" or api == "Rummage":
        return [Event("Draw", "you", 1), Event("Discard", "you", 1)]
    if api == "Mill":
        amt, var = amount_of(card, node.get("NumCards"))
        return [Event("Mill", tgt or "you", amt, var)]
    if api in ("Destroy", "DestroyAll", "Sacrifice", "SacrificeAll"):
        return [Event("Dies", "any", 1)]
    if api in ("Token", "CopyPermanent"):
        return [Event("Token", "you", 1)]
    if api in ("PutCounter", "PutCounterAll"):
        on_self = node.get("Defined", "").startswith("Self")
        return [Event("PutCounter", "you", 1, card=card if on_self else None,
                      note="on self" if on_self else "", subtype=node.get("CounterType", ""))]
    if api == "AddPhase":
        return [Event("Signal", "you", 1, note="ExtraPhase:" + node.get("ExtraPhase", ""))]
    if api == "ChangeZone":
        dst, org = node.get("Destination", ""), node.get("Origin", "")
        if dst == "Graveyard" and org == "Battlefield":
            return [Event("Dies", "any", 1)]
        return []
    if api in NEUTRAL or not api:
        return []
    _note_unknown(api)
    return []


def lower_cost(card: Card, cost: str | None) -> list[Event]:
    """Costs are events too: PayLife<X> is a life loss for you."""
    if not cost:
        return []
    evs = []
    for m in re.finditer(r"PayLife<([^>/]+)", cost):
        amt, var = amount_of(card, m.group(1))
        evs.append(Event("LoseLife", "you", amt, var, note="paid as a cost"))
    if "Discard<" in cost:
        evs.append(Event("Discard", "you", 1, note="cost"))
    if "Sac<" in cost:
        evs.append(Event("Dies", "any", 1, note="sacrificed as a cost"))
    return evs


def mana_in_cost(cost: str | None) -> int:
    if not cost:
        return 0
    total = 0
    for tok in cost.split():
        if tok.isdigit():
            total += int(tok)
        elif tok in ("W", "U", "B", "R", "G", "C") or re.fullmatch(r"[WUBRG]/[WUBRGP]", tok):
            total += 1
    return total


# --------------------------------------------------------------------------- listeners


@dataclass
class Listener:
    card: Card
    mode: str                         # Forge trigger mode
    pattern_kind: str                 # event kind it waits for
    who: str | None = None            # whose event (you/opp/any)
    card_filter: str | None = None    # Valid spec on the event's card
    source_filter: str | None = None  # for damage: which sources count
    phase: str | None = None
    condition: tuple[str, int] | None = None   # (counter name, threshold)
    effects: list[Event] = field(default_factory=list)
    text: str = ""
    combat_only: bool = False
    optional: bool = False            # "you may": the controller can stop a loop here
    limit: int | None = None          # "only once each turn" (ActivationLimit$ / ResolvedLimit$)
    unless_cost: bool = False         # someone can pay to stop the effect
    self_only: bool = False           # waits for something happening to this card itself
    counter_type: str = ""            # for counter triggers: which counter type

    @property
    def is_end_step(self) -> bool:
        return self.pattern_kind == "Phase" and self.phase == END_STEP

    def matches(self, e: Event) -> bool:
        if e.kind == "Signal":
            return self.pattern_kind == "Signal" and self.mode in e.note
        kinds = {self.pattern_kind}
        if self.pattern_kind == "LoseLife":
            kinds.add("Damage")                  # taxonomy: damage to a player is life loss
        if e.kind not in kinds:
            return False
        if self.self_only and not (e.card is self.card and "on self" in e.note):
            return False
        if self.counter_type and e.subtype and e.subtype != self.counter_type:
            return False
        if self.who and self.who != "any" and e.who not in (self.who, "any"):
            return False
        if self.pattern_kind == "Cast":
            return e.card is not None and card_matches(self.card_filter, e.card)
        if self.pattern_kind == "Damage":
            if self.combat_only:
                return False                         # nothing in the propagator is combat damage
            if self.source_filter and e.card is not None:
                return card_matches(self.source_filter, e.card, strict=True)
        return True


TRIGGER_LOWERING = {
    # Forge mode    -> (event kind, param holding the player, param holding a card filter)
    "SpellCast":   ("Cast", "ValidActivatingPlayer", "ValidCard"),
    "LifeGained":  ("GainLife", "ValidPlayer", None),
    "LifeLost":    ("LoseLife", "ValidPlayer", None),
    "LifeLostAll": ("LoseLife", "ValidPlayer", None),
    "DamageDone":  ("Damage", "ValidTarget", None),
    "DamageDoneOnce": ("Damage", "ValidTarget", None),
    "DamageAll":   ("Damage", "ValidTarget", None),
    "Drawn":       ("Draw", "ValidPlayer", None),
    "Discarded":   ("Discard", "ValidPlayer", None),
    "DiscardedAll": ("Discard", "ValidPlayer", None),
    "Connives":    ("Signal", None, None),
    "Phase":       ("Phase", "ValidPlayer", None),
    "Milled":      ("Mill", "ValidPlayer", None),
    "MilledAll":   ("Mill", "ValidPlayer", None),
    "CounterAdded": ("PutCounter", None, None),
    "CounterAddedOnce": ("PutCounter", None, None),
    "TokenCreated": ("Token", None, None),
}

# Condition SVars we understand: Forge count expression -> propagator counter
CONDITION_COUNTERS = {
    "HighestLifeLostThisTurn": "max_life_lost",
    "OppLifeLostThisTurn": "opp_life_lost",
    "YouLifeLostThisTurn": "you_life_lost",
    "LifeYouGainedThisTurn": "you_life_gained",
}


def lower_listener(card: Card, trig: dict) -> Listener | None:
    mode = trig.get("Mode", "")
    if mode == "ChangesZone" and trig.get("ValidCard", "").startswith("Card.Self"):
        return None                     # "when this enters/dies": part of the card's own use
    if mode not in TRIGGER_LOWERING:
        _note_unknown("T:" + mode)
        return None
    kind, who_key, filt_key = TRIGGER_LOWERING[mode]
    who = player_of(trig.get(who_key)) if who_key else None
    if mode == "DamageDone" and trig.get("ValidSource", "").startswith("Card.Self"):
        return None                     # only this card's own damage
    if kind in ("Damage", "LoseLife", "GainLife", "Draw", "Discard", "Mill") and who_key and who is None:
        return None                     # waits on a permanent, not a player: not tracked yet
    lst = Listener(card=card, mode=mode, pattern_kind=kind, who=who,
                   combat_only=trig.get("CombatDamage") == "True",
                   optional="OptionalDecider" in trig,
                   counter_type=trig.get("CounterType", "") if kind == "PutCounter" else "",
                   self_only=kind == "PutCounter" and trig.get("ValidCard", "").startswith("Card.Self"),
                   limit=int(trig.get("ActivationLimit") or trig.get("ResolvedLimit") or 0) or None,
                   card_filter=trig.get(filt_key) if filt_key else None,
                   source_filter=trig.get("ValidSource"),
                   phase=trig.get("Phase"), text=trig.get("TriggerDescription", ""))
    if trig.get("CheckSVar"):
        expr = card.svars.get(trig["CheckSVar"], "")
        cmp_ = re.match(r"GE(\d+)", trig.get("SVarCompare", ""))
        for k, counter in CONDITION_COUNTERS.items():
            if k in expr and cmp_:
                lst.condition = (counter, int(cmp_.group(1)))
    if trig.get("CounterAmount") or trig.get("Number"):
        lst.limit = 1                   # "the tenth counter" / "your second card each turn": once
    for node in card.svar_chain(trig.get("Execute")):
        lst.effects.extend(lower_effect(card, node))
        lst.unless_cost |= "UnlessCost" in node or "Cost" in node   # a payment each time
        lst.optional |= node.get("Optional") == "True"
    return lst


# --------------------------------------------------------------------------- uses & modifiers


@dataclass
class Use:
    """One way a card does something: cast it, activate an ability, or one of its triggers."""
    card: Card
    label: str
    events: list[Event]
    repeat: float
    extra_mana: int = 0
    reliability: float = 1.0


@dataclass
class Modifier:
    card: Card
    kind: str                 # ExtraPhase / DamageAdd / DamageMult
    value: float | str
    source_filter: str | None = None
    text: str = ""


def uses_of(card: Card) -> list[Use]:
    uses: list[Use] = []
    if card.is_spell:
        evs = [Event("Cast", "you", 1, card=card)]
        for a in card.abilities:
            if "SP" in a:
                evs += lower_cost(card, a.get("Cost"))
                for node in card.ability_chain(a):
                    evs += lower_effect(card, node)
                break
        for t in card.triggers:        # enters-the-battlefield and cast triggers belong to casting it
            if t.get("ValidCard", "").startswith("Card.Self") and t.get("Mode") in ("ChangesZone", "SpellCast") \
                    and t.get("Destination", "Battlefield") == "Battlefield":
                for node in card.svar_chain(t.get("Execute")):
                    evs += lower_effect(card, node)
        uses.append(Use(card, "cast", evs, repeat=1))
    for a in card.abilities:
        if "AB" in a:
            cost = a.get("Cost", "")
            evs = lower_cost(card, cost)
            for node in card.ability_chain(a):
                evs += lower_effect(card, node)
            if evs:
                uses.append(Use(card, "activate: " + a.get("SpellDescription", a["AB"])[:70], evs,
                                repeat=3 if (" T" in f" {cost}" or mana_in_cost(cost)) else 2,
                                extra_mana=mana_in_cost(cost)))
    for t in card.triggers:
        if t.get("ValidCard", "").startswith("Card.Self") and t.get("Mode") == "ChangesZone":
            continue
        evs = []
        for node in card.svar_chain(t.get("Execute")):
            evs += lower_effect(card, node)
        if evs:
            uses.append(Use(card, "trigger: " + t.get("TriggerDescription", t.get("Mode", ""))[:70],
                            evs, repeat=2, reliability=0.6))
    return uses


def modifiers_of(card: Card) -> list[Modifier]:
    mods: list[Modifier] = []
    for uses_nodes in [card.ability_chain(a) for a in card.abilities] + \
            [card.svar_chain(t.get("Execute")) for t in card.triggers]:
        for node in uses_nodes:
            if (node.get("DB") or node.get("AB") or node.get("SP")) == "AddPhase":
                mods.append(Modifier(card, "ExtraPhase", node.get("ExtraPhase", ""),
                                     text="adds an extra " + node.get("ExtraPhase", "phase")))
    for r in card.replacements:
        if r.get("Event") != "DamageDone":
            continue
        tgt = r.get("ValidTarget", "")
        if "Opponent" not in tgt and "Player" not in tgt:
            continue
        sv = card.svars.get(r.get("ReplaceWith", ""), "")
        x = card.svars.get("X", "")
        if "Twice" in sv or "Twice" in x or "Times.2" in x or "Double" in r.get("Description", ""):
            mods.append(Modifier(card, "DamageMult", 2, r.get("ValidSource"), r.get("Description", "")))
        else:
            m = re.search(r"Plus\.(\d+)", x)
            if m:
                mods.append(Modifier(card, "DamageAdd", int(m.group(1)), r.get("ValidSource"),
                                     r.get("Description", "")))
    return mods


# --------------------------------------------------------------------------- whole card


@dataclass
class LoweredCard:
    """Everything lowering says about one card."""
    card: Card
    listeners_at: dict[int, Listener]     # index of the T: line -> listener
    uses: list[Use]
    modifiers: list[Modifier]
    unknown: list[str] = field(default_factory=list)   # empty = fully lowered

    @classmethod
    def from_card(cls, card: Card) -> LoweredCard:
        listeners_at: dict[int, Listener] = {}
        with collect_unknown() as unknown:
            uses = uses_of(card)
            for index, trigger in enumerate(card.triggers):
                listener = lower_listener(card, trigger)
                if listener is not None:
                    listeners_at[index] = listener
            modifiers = modifiers_of(card)
        return cls(card, listeners_at, uses, modifiers, unknown)

    @property
    def listeners(self) -> list[Listener]:
        return list(self.listeners_at.values())

    def battlefield_listeners(self) -> list[Listener]:
        """The listeners that work while the card is on the battlefield."""
        listeners: list[Listener] = []
        for index, listener in self.listeners_at.items():
            if self.card.works_on_battlefield(self.card.triggers[index]):
                listeners.append(listener)
        return listeners

    def effects_without_listener(self) -> list[Event]:
        """Effects of the battlefield triggers whose cause the event model can't express.

        Leaves out "when this enters / dies": it happens once, not turn after turn.
        """
        effects: list[Event] = []
        for index, trigger in enumerate(self.card.triggers):
            on_itself = trigger.get("ValidCard", "").startswith("Card.Self")
            if index in self.listeners_at or (trigger.get("Mode") == "ChangesZone" and on_itself):
                continue
            if not self.card.works_on_battlefield(trigger):
                continue
            for node in self.card.svar_chain(trigger.get("Execute")):
                effects.extend(lower_effect(self.card, node))
        return effects

    @property
    def is_fully_lowered(self) -> bool:
        return not self.unknown
