"""What a requirement asks about and its context does not contain (issue #117).

A knowledge page says which files were chosen; this says what they
leave out. The features of a requirement are the names it gives and
its other words, weighted by how rare they are in the repository. One
is covered when the text or the path of a chosen file contains it, so
that ``grep -i`` in those files settles any doubt. Only a report: it
takes no part in choosing files.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .parse import FileInfo
from .retrieve import (
    _CJK_RE, _IDENTIFIER_PART_RE, _TOKEN_RE, TfIdfIndex, _outside_fences,
    extract_seed_identifiers, tokenize)
from .words import is_test_path

MAX_UNCOVERED = 10
# As in TfIdfIndex, where the names a file defines count three times.
_NAMED = 3.0
# Shorter words turn up inside unrelated ones ("ui" in "build").
_MIN_PART = 4
# Addresses and hidden notes of issue templates are not about the code.
_ASIDE_RE = re.compile(r"<!--.*?-->|https?://[^\s)>\]，。；）》]+", re.S)
_NAME_ALONE_RE = re.compile(r"`([A-Za-z_][\w.]*)(?:\(\))?`")


@dataclass(frozen=True)
class Feature:
    term: str  # as the requirement writes it
    weight: float
    named: bool  # quoted, or written as only code is


@dataclass(frozen=True)
class Gap:
    term: str
    weight: float
    named: bool
    files: int  # how many of the other files contain it
    example: str | None  # the one that fits best, tests last


@dataclass(frozen=True)
class Coverage:
    share: float | None  # of the weight; None when nothing can be compared
    gaps: tuple[Gap, ...]  # heaviest first, at most MAX_UNCOVERED
    total: int  # how many features are not covered
    chinese: bool  # the requirement has Chinese text, which is not measured


def features(index: TfIdfIndex, req_text: str) -> list[Feature]:
    """The features, quoted names first, in the order they appear.

    Chinese text is left out. ``tokenize`` cuts it into pairs of
    characters, most of which are no words, and one translated README is
    enough to make every pair look like something the files lack.
    """
    text = _ASIDE_RE.sub(" ", req_text)
    # The weight of a quoted name no file has: as rare as can be.
    rarest = max(index.idf.values(), default=1.0)
    found: dict[str, Feature] = {}
    prose = _outside_fences(text)
    quoted = extract_seed_identifiers(prose)
    # `all` or `Query.all` is a name; the "all" in `git add all files` is not.
    exact = {part for name in _NAME_ALONE_RE.findall(prose) for part in name.split(".")}
    for name in quoted:
        words = tokenize(name)
        if words or _compound(name) or name in exact:
            weight = max((index.idf.get(word, rarest) for word in words), default=1.0)
            found.setdefault(name.lower(), Feature(name, weight * _NAMED, True))
    for raw in _TOKEN_RE.findall(text):
        words = tokenize(raw)
        if raw in quoted:
            continue
        if _compound(raw):  # a name such as max_width, not two words
            weight = max((index.idf.get(word, 1.0) for word in words), default=1.0)
            found.setdefault(raw.lower(), Feature(raw, weight, True))
        elif words:
            found.setdefault(words[0], Feature(words[0], index.idf.get(words[0], 1.0), False))
    return list(found.values())


def _compound(name: str) -> bool:
    """Counts every part: ``tokenize`` drops the "use" of use_cache."""
    return len(_IDENTIFIER_PART_RE.findall(name)) > 1


def percent(share: float) -> str:
    """Rounded down: 100% is only said when nothing is missing."""
    return f"{int(round(share * 10**4)) // 100}%"


class _File:
    def __init__(self, path: str, info: FileInfo, words: Mapping[str, int]) -> None:
        self._text = f"{path}\n{info.text}".lower()
        self._words = words.keys() | set(tokenize(path))

    def has(self, feature: Feature) -> bool:
        term = feature.term.lower()
        if len(term) < _MIN_PART:
            # `id` is not the name user_id, but that is about an id.
            return bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", self._text)) \
                if feature.named else term in self._words
        if len(term) > _MIN_PART and term.endswith("s") and not term.endswith("ss"):
            term = term[:-1]  # "options" is covered by "option"
        return term in self._text


def measure(files: dict[str, FileInfo], index: TfIdfIndex, req_text: str,
            chosen: Iterable[str], scores: Mapping[str, float]) -> Coverage:
    wanted = features(index, req_text)
    chosen = set(chosen)

    def read(path: str) -> _File:
        return _File(path, files[path], index.doc_tokens[path])

    inside = [read(path) for path in sorted(chosen)]
    missing = [f for f in wanted if not any(file.has(f) for file in inside)]
    missing.sort(key=lambda f: (-round(f.weight, 9), f.term))
    shown = missing[:MAX_UNCOVERED]
    where: dict[str, list[str]] = {f.term: [] for f in shown}
    if shown:
        for path in sorted(files.keys() - chosen, key=lambda p: (
                is_test_path(p), -round(scores[p], 9), p)):
            file = read(path)
            for feature in shown:
                if file.has(feature):
                    where[feature.term].append(path)
    # Whole sums, so that the order of adding cannot change the result.
    weigh = lambda found: sum(round(f.weight * 10**6) for f in found)  # noqa: E731
    total = weigh(wanted)
    return Coverage(
        share=round(1 - weigh(missing) / total, 4) if total else None,
        gaps=tuple(Gap(f.term, round(f.weight, 3), f.named, len(where[f.term]),
                       next(iter(where[f.term]), None)) for f in shown),
        total=len(missing), chinese=bool(_CJK_RE.search(req_text)))
