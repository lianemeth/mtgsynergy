import pytest

pytest.importorskip("sqlalchemy")

from db.filters import CardFilter, FilterAlternative
from db.models import CardRecord


def sql(source):
    return CardFilter(source).sql(CardRecord)


def test_parse_alternative():
    assert FilterAlternative.parse(" Creature.Red+cmcGE3") == FilterAlternative("Creature", ("Red", "cmcGE3"))
    assert FilterAlternative.parse("Land") == FilterAlternative("Land", ())


@pytest.mark.parametrize("source, expected", [
    ("Creature", "cards.types @> ARRAY['Creature']"),
    ("Card.Creature", "cards.types @> ARRAY['Creature']"),
    ("Card.nonLand", "NOT (cards.types @> ARRAY['Land'])"),
    ("Card.Red", "'R' = ANY (cards.colors)"),
    ("Card.RedSource", "'R' = ANY (cards.colors)"),
    ("Card.cmcGE3", "cards.mv >= 3"),
    ("Card.cmcLE3", "cards.mv <= 3"),
    ("Card.cmcEQ3", "cards.mv = 3"),
    ("Card.cmcGT3", "cards.mv > 3"),
    ("Card.cmcLT3", "cards.mv < 3")])
def test_each_property(source, expected):
    assert sql(source).replace("((", "(").replace("))", ")") == expected


def test_permanent_covers_every_type_that_stays_on_the_battlefield():
    condition = sql("Permanent")
    assert "'Creature'" in condition and "'Battle'" in condition
    assert "'Instant'" not in condition and "'Sorcery'" not in condition


def test_properties_are_combined_with_and():
    assert sql("Creature.Red+cmcGE3") == (
        "(cards.types @> ARRAY['Creature']) AND 'R' = ANY (cards.colors) AND cards.mv >= 3")


def test_alternatives_are_combined_with_or():
    assert " OR " in sql("Instant,Sorcery")


def test_properties_sql_cannot_express_are_left_out():
    assert sql("Creature.YouCtrl+cmcGE3+attacking") == sql("Creature.cmcGE3")


@pytest.mark.parametrize("source", [None, "", "Card", "Card.YouCtrl", "Elf", "Creature,Card.YouCtrl",
                                    "Card.cmcGEX", "Card.nonToken"])
def test_filters_that_cannot_restrict_have_no_condition(source):
    assert sql(source) is None


def test_tree_keeps_every_property():
    assert CardFilter("Creature.YouCtrl+cmcGE3,Land").tree() == {"any": [
        {"base": "Creature", "all": ["YouCtrl", "cmcGE3"]}, {"base": "Land", "all": []}]}
    assert CardFilter(None).tree() is None


def test_matches_uses_the_reference_implementation(spell, engine_card):
    card_filter = CardFilter("Card.nonCreature")
    assert card_filter.matches(spell.card)
    assert not card_filter.matches(engine_card.card)
