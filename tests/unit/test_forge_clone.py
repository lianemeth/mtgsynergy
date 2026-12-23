import subprocess

import pytest

pytest.importorskip("sqlalchemy")

from db.forge_clone import ForgeClone, Script
from forge import load_cards


@pytest.fixture
def clone(repository):
    return ForgeClone(str(repository.resources))


def shas(clone):
    return {script.path: script.sha for script in clone.scripts()}


def test_scripts_have_git_blob_shas(clone, repository):
    path = "b/test_bolt.txt"
    expected = subprocess.run(["git", "hash-object", repository.script(path)], cwd=repository.root,
                              capture_output=True, text=True, check=True).stdout.strip()
    assert shas(clone)[path] == expected


def test_scripts_are_in_load_cards_order(clone):
    names = [clone.parse(script).name for script in clone.scripts()]
    assert names == list(load_cards(clone.cardsfolder))


def test_uncommitted_edits_change_the_sha(clone, repository):
    before = shas(clone)
    repository.replace("b/test_bolt.txt", "NumDmg$ 3", "NumDmg$ 4")
    edited = shas(clone)
    assert {path for path in before if before[path] != edited[path]} == {"b/test_bolt.txt"}
    repository.commit()
    assert shas(clone) == edited


def test_untracked_and_deleted_scripts(clone, repository):
    repository.write("n/new.txt", "Name:New Card\nTypes:Land\n")
    repository.write("n/readme.md", "not a script")
    repository.script("b/test_bolt.txt").unlink()
    assert set(shas(clone)) == {"e/test_engine.txt", "l/test_land.txt", "n/new.txt"}


def test_parse(clone, repository):
    repository.write("n/nameless.txt", "Types:Land\n")
    assert clone.parse(Script("l/test_land.txt", "")).path == "l/test_land.txt"
    assert clone.parse(Script("n/nameless.txt", "")) is None


def test_commit_and_legal_names(clone, repository):
    before = clone.commit()
    repository.set_legal("Test Bolt")
    repository.commit()
    assert clone.commit() != before
    assert clone.legal_names() == {"Test Bolt"}
