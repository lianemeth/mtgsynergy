import pytest

from dataset import Coverage, Dataset


def test_coverage_counts_cards_and_unknown_nodes(spell, engine_card):
    coverage = Coverage.measure([spell, engine_card, engine_card])
    assert (coverage.cards, coverage.fully_lowered) == (3, 1)
    assert coverage.unknown == {"T:NoSuchMode": 2}
    assert coverage.share == pytest.approx(1 / 3)


def test_coverage_of_nothing():
    assert Coverage.measure([]).share == 0


def test_from_files_selects_the_pool(repository):
    repository.write("o/other.txt", "Name:Blue Card\nManaCost:U\nTypes:Instant\n")
    repository.write("r/rebalanced.txt", "Name:A-Test Land\nTypes:Land\n")
    repository.write("p/plane.txt", "Name:Test Plane\nTypes:Plane Test\n")
    repository.write("i/illegal.txt", "Name:Illegal Card\nTypes:Land\n")
    repository.write("w/white.txt", "Name:White Card\nManaCost:W\nTypes:Instant\n")
    repository.set_legal("Test Engine", "Test Bolt", "Test Land", "Blue Card", "A-Test Land",
                         "Test Plane", "White Card")
    data = Dataset.from_files(str(repository.resources), "Test Engine", ["Illegal Card", "Missing"])
    # not the seed, not off-colour (blue, red), rebalanced, illegal or a plane
    assert {lowered.card.name for lowered in data.pool} == {"Test Land", "White Card"}
    assert set(data.named) == {"Illegal Card"}
    assert data.coverage.cards == 6                      # all colours, without the plane


def test_from_files_with_an_unknown_seed(repository):
    with pytest.raises(LookupError, match="Missing"):
        Dataset.from_files(str(repository.resources), "Missing")
