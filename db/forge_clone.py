"""Read access to the card data inside a Forge git clone."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from forge import Card, legal_pool, parse_script

SCRIPT_SUFFIX = ".txt"


@dataclass(frozen=True)
class Script:
    """One card script: its path within cardsfolder and the git blob sha of its content."""
    path: str
    sha: str


class ForgeClone:
    """The `forge-gui/res` directory of a Forge clone.

    Git already knows the hash of every committed script, so finding what changed since the last
    import needs no file reads. Only files that differ from the index are hashed from disk.
    """

    def __init__(self, resources: str) -> None:
        self.cardsfolder = os.path.join(resources, "cardsfolder")
        self.editions = os.path.join(resources, "editions")

    def commit(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def legal_names(self) -> set[str]:
        return legal_pool(self.editions)

    def parse(self, script: Script) -> Card | None:
        """Parse a script; None if it defines no card."""
        path = os.path.join(self.cardsfolder, script.path)
        with open(path, encoding="utf-8", errors="replace") as file:
            return parse_script(file.read(), script.path)

    def scripts(self) -> list[Script]:
        """Every script on disk, in the order `forge.load_cards` reads them."""
        paths = self._script_paths()
        shas = self._committed_shas()
        for modified in self._git_list("ls-files", "-m", "-z"):
            shas.pop(modified, None)
        shas.update(self._hash_files([path for path in paths if path not in shas]))
        return [Script(path, shas[path]) for path in paths]

    def _script_paths(self) -> list[str]:
        paths: list[str] = []
        for directory, _, files in os.walk(self.cardsfolder):
            for file in files:
                if file.endswith(SCRIPT_SUFFIX):
                    path = os.path.relpath(os.path.join(directory, file), self.cardsfolder)
                    paths.append(path.replace(os.sep, "/"))
        return paths

    def _committed_shas(self) -> dict[str, str]:
        shas: dict[str, str] = {}
        for entry in self._git_list("ls-files", "-s", "-z"):
            # "<mode> <sha> <stage>\t<path>"
            description, _, path = entry.partition("\t")
            _, sha, _ = description.split()
            shas[path] = sha
        return shas

    def _hash_files(self, paths: list[str]) -> dict[str, str]:
        if not paths:
            return {}
        # hash-object resolves paths read from stdin against the top of the clone
        prefix = self._git("rev-parse", "--show-prefix").strip()
        lines = "".join(f"{prefix}{path}\n" for path in paths)
        shas = self._git("hash-object", "--stdin-paths", stdin=lines).split()
        return dict(zip(paths, shas, strict=True))

    def _git_list(self, *arguments: str) -> list[str]:
        """Output of a git command that separates its entries with NUL (`-z`)."""
        return self._git(*arguments).split("\0")[:-1]

    def _git(self, *arguments: str, stdin: str | None = None) -> str:
        result = subprocess.run(["git", *arguments], cwd=self.cardsfolder, input=stdin, check=True,
                                encoding="utf-8", stdout=subprocess.PIPE)
        return result.stdout
