"""Fixtures shared by all tests.

Unit tests use small invented cards and need nothing else. Integration tests need the Forge clone
(FORGE_RES) and, for storage, a database (DATABASE_URL); without them they are skipped.
"""
import subprocess

import pytest

from forge import parse_script
from lowering import LoweredCard

SPELL = """Name:Test Bolt
ManaCost:1 R
Types:Instant
K:Storm
A:SP$ DealDamage | Cost$ 1 R | ValidTgts$ Any | NumDmg$ 3 | SpellDescription$ Deals 3 damage.
DeckHas:Ability$Token | Type$Goblin
Oracle:Test Bolt deals 3 damage to any target.
"""

# one card with every kind of lowered part: a filtered listener, a conditional one with an
# inherited amount, an unknown trigger, an activated ability and both kinds of modifier value
ENGINE = """Name:Test Engine
ManaCost:2 W B
Types:Legendary Creature Human Wizard
PT:2/2
T:Mode$ SpellCast | ValidCard$ Card.nonCreature+cmcGE3 | ValidActivatingPlayer$ You | Execute$ TrigDrain | TriggerDescription$ Whenever you cast a big spell, drain.
T:Mode$ NoSuchMode | Execute$ TrigDrain | TriggerDescription$ Not understood.
T:Mode$ LifeGained | ValidPlayer$ You | CheckSVar$ Gained | SVarCompare$ GE4 | OptionalDecider$ You | Execute$ TrigLose | TriggerDescription$ Whenever you gain life, that much.
A:AB$ Draw | Cost$ 2 T PayLife<2> | NumCards$ 1 | SubAbility$ DBPhase | SpellDescription$ Draw a card.
R:Event$ DamageDone | ValidSource$ Card.Red | ValidTarget$ Opponent | ReplaceWith$ Dbl | Description$ Double it.
SVar:TrigDrain:DB$ LoseLife | Defined$ Player.Opponent | LifeAmount$ 2 | SubAbility$ DBGain
SVar:DBGain:DB$ GainLife | Defined$ You | LifeAmount$ 2
SVar:TrigLose:DB$ LoseLife | Defined$ Player.Opponent | LifeAmount$ Much
SVar:Much:TriggerCount$LifeAmount
SVar:Gained:Count$LifeYouGainedThisTurn
SVar:DBPhase:DB$ AddPhase | ExtraPhase$ Upkeep
SVar:Dbl:DB$ ReplaceEffect | VarName$ DamageAmount | VarValue$ ReplaceCount$DamageAmount/Twice
Oracle:{G}: This makes the identity wider than the cost.
"""

LAND = """Name:Test Land
ManaCost:no cost
Types:Land
Oracle:
"""

SCRIPTS = {"b/test_bolt.txt": SPELL, "e/test_engine.txt": ENGINE, "l/test_land.txt": LAND}


class ScriptRepository:
    """A git repository laid out like forge-gui/res, holding the invented cards."""

    def __init__(self, root):
        self.root = root
        self.resources = root / "forge-gui" / "res"
        self.git("init", "-q")
        for path, content in SCRIPTS.items():
            self.write(path, content)
        self.set_legal("Test Bolt", "Test Engine", "Test Land")
        self.commit()

    def script(self, path):
        return self.resources / "cardsfolder" / path

    def write(self, path, content):
        self.script(path).parent.mkdir(parents=True, exist_ok=True)
        self.script(path).write_text(content, encoding="utf-8")

    def replace(self, path, old, new):
        content = self.script(path).read_text(encoding="utf-8")
        assert old in content
        self.write(path, content.replace(old, new))

    def set_legal(self, *names):
        editions = self.resources / "editions"
        editions.mkdir(parents=True, exist_ok=True)
        lines = ["[metadata]", "Type=Expansion", "", "[cards]"]
        for number, name in enumerate(names, 1):
            lines.append(f"{number} R {name}")
        (editions / "Test.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "scripts")

    def git(self, *arguments):
        self.root.mkdir(parents=True, exist_ok=True)
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *arguments], cwd=self.root, check=True)


@pytest.fixture
def spell():
    return LoweredCard.from_card(parse_script(SPELL))


@pytest.fixture
def engine_card():
    return LoweredCard.from_card(parse_script(ENGINE))


@pytest.fixture
def repository(tmp_path):
    return ScriptRepository(tmp_path / "forge")
