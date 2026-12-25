"""Files whose definitions fit the title of a requirement.

A pasted issue is mostly logs and code, which pull in files that merely
share their words; its title says what it is about. The definitions are
ranked against it as ``reqkb find`` does, from the parsed files instead
of an atom index (docs/blind-benchmark.md).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .capabilities import rank
from .parse import FileInfo
from .retrieve import tokenize
from .words import FileWords, is_test_path

MAX_TITLE_CHARS = 300  # GitHub allows 256; a longer first line is a paragraph
_MEMBERS = 3  # definitions kept per capability, as find shows


def title_of(req_id: str, req_text: str) -> str | None:
    """The first line, unless it is only an id or a section name.

    Requirement documents written for this tool open with their id
    (``# req-hub``) and name the code they are about; nothing is looked
    up for them.
    """
    first = next((line.strip() for line in req_text.splitlines() if line.strip()), "")
    title = re.sub(r"^#\s+|\s+#+$", "", first)
    if title.startswith(("#", "```", "~~~", "<!--")) or len(title) > MAX_TITLE_CHARS:
        return None
    if len(title.split()) < 2 and len(re.findall(r"[\u4e00-\u9fff]", title)) < 5:
        return None
    return title if set(tokenize(title)) - set(tokenize(req_id)) else None


class Words:
    """What ``rank`` reads of a snapshot, worked out for one question."""

    def __init__(self, files: dict[str, FileInfo], question: str) -> None:
        self._entries: dict[str, list[tuple[int, int, int]]] = {
            word: [] for word in tokenize(question)}
        self._places: list[tuple[str, str, str]] = []
        weights = 0
        for path in sorted(files):
            info = files[path]
            if not info.definitions or is_test_path(path):
                continue
            file_words = FileWords(path, info.lines)
            for item in info.definitions:
                if re.fullmatch(r"statement_\d+_\d+", item.qualname):
                    continue  # an unnamed SQL statement
                found = file_words.weigh(
                    [item.qualname], item.signature, item.docstring,
                    None if item.is_class else (item.start_line, item.end_line))
                number, length = len(self._places), found.total()
                self._places.append((path, item.qualname, "implementation"))
                weights += length
                for word, entries in self._entries.items():
                    if word in found:
                        entries.append((number, found[word], length))
        self._mean = weights / max(1, len(self._places)) or 1.0

    def word_stats(self) -> tuple[int, float]:
        return len(self._places), self._mean

    def word_entries(self, word: str) -> list[tuple[int, int, int]]:
        return self._entries[word]

    def places(self, numbers: Iterable[int]) -> dict[int, tuple[str, str, str]]:
        return {number: self._places[number] for number in numbers}


def nearest(files: dict[str, FileInfo], title: str, limit: int) -> dict[str, list[str]]:
    """The first ``limit`` files, each with the parts of the capability
    that brought it in."""
    index = Words(files, title)
    found: dict[str, list[str]] = {}
    for (path, _), numbers in rank(index, title)[0]:
        if len(found) == limit:
            break
        if path not in found:
            found[path] = [
                name for _, name, _ in index.places(numbers[:_MEMBERS]).values()]
    return found
