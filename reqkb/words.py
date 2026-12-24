"""Words describing each definition, for finding it by intent.

A word counts more in the name of a definition than in its code
(``WEIGHTS``). Counts are kept per word, packed, so that a question
reads only the few words it contains.
"""

from __future__ import annotations

import struct
from collections import Counter
from collections.abc import Iterable

from .retrieve import tokenize

# Tenths. Tried on the development cases of tools/find_bench.py, where
# moving any of them a little changes hardly anything.
WEIGHTS = {"name": 30, "signature": 10, "docstring": 10, "path": 10, "code": 3}
_ENTRY = struct.Struct("<IH")  # atom number, weight


def is_test_path(path: str) -> bool:
    """Whether a file only serves tests. A directory ``test`` does not
    tell: packages such as ``django.test`` are part of the product."""
    *directories, name = path.split("/")
    stem, *endings = name.split(".")
    return "tests" in directories or "__tests__" in directories or name == "conftest.py" \
        or stem.startswith("test_") or stem.endswith("_test") \
        or bool({"test", "spec"} & set(endings))


class FileWords:
    """Weighs the words of definitions in one file."""

    def __init__(self, path: str, lines: list[str]) -> None:
        self._lines = [tokenize(line) for line in lines]
        self._path = tokenize(path.rpartition(".")[0].replace("/", " "))

    def weigh(self, names: Iterable[str], signature: str | None, docstring: str | None,
              code: tuple[int, int] | None) -> Counter:
        """``code`` is a line range, or None for a class, whose methods
        are found by themselves."""
        found: Counter = Counter()
        for key, words in (
                ("name", [word for name in names for word in tokenize(name)]),
                ("signature", tokenize(signature or "")), ("docstring", tokenize(docstring or "")),
                ("path", self._path)):
            for word in words:
                found[word] += WEIGHTS[key]
        for words in self._lines[code[0] - 1:code[1]] if code else ():
            for word in words:
                found[word] += WEIGHTS["code"]
        return found


def pack(entries: list[tuple[int, int]]) -> bytes:
    return b"".join(_ENTRY.pack(number, min(weight, 0xFFFF)) for number, weight in entries)


def unpack(data: bytes) -> Iterable[tuple[int, int]]:
    return _ENTRY.iter_unpack(data)
