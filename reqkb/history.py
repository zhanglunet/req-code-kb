"""Files that earlier changes touched for reasons like the requirement's.

A requirement and the code often use different words. The message of an old
change has both sides: what somebody wanted, and the files it took. The
messages are ranked against the title of the requirement by the words they
share; nothing is asked of a model (docs/blind-benchmark.md).
"""

from __future__ import annotations

import math
import os
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import NamedTuple

from .parse import FileInfo
from .retrieve import tokenize
from .words import is_test_path

MAX_COMMITS = 5000
MAX_FILES = 20  # a change to more files says little about each of them
_NEAREST = 30  # changes that have a say
_NAMED = 2  # changes named as the reason for a file

_MERGE_RE = re.compile(r"Merge (?:pull request|branch|branches|remote-tracking|tag|commit)\b")
_NOISE_RE = re.compile(r"[A-Z][\w-]*-(?:by|id|session|url|on|to): |See merge request |\(cherry picked from ", re.I)


class Change(NamedTuple):
    sha: str
    title: str
    text: str  # the title and the first paragraph below it
    files: tuple[str, ...]  # by their names of today


@dataclass
class History:
    """The changes that led to the commit that is checked out, newest first."""

    changes: list[Change] = field(default_factory=list)
    broad: int = 0  # changes left out because they touch too many files
    lost: int = 0  # paths in old changes that lead to no file of today


class _Commit(NamedTuple):
    parents: list[str]
    text: str
    edits: list[tuple[str, str, str]]  # letter, path, path before a rename


def _said(message: str) -> str:
    """What a message says. A merge has the title of its pull request below
    the line that git writes, or says nothing."""
    parts = [part for part in re.split(r"\n\s*\n", message.strip()) if part.strip()]
    if parts and _MERGE_RE.match(parts[0]):
        del parts[0]
    return "\n".join(line.strip() for part in parts[:2] for line in part.strip().splitlines()
                     if not _NOISE_RE.match(line)).strip()


def _git(repo: str, *args: str) -> bytes:
    """What git prints, or nothing if it fails or is not installed."""
    try:
        done = subprocess.run(["git", "-C", repo, *args], capture_output=True, check=False,
                              env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
    except OSError:
        return b""
    return b"" if done.returncode else done.stdout


def _log(repo: str, limit: int, *which: str) -> dict[str, _Commit]:
    """The last commits before HEAD, a merge with all it brought in."""
    # A clone without old file contents would download them one by one to
    # compare them: there, only files moved unchanged are followed.
    partial = _git(repo, "config", "--get-regexp", r"^remote\..*\.promisor$")
    # Empty outside a repository, before the first commit, or if git is older than 2.31.
    out = _git(repo, "log", f"-n{limit}", "--topo-order", "--diff-merges=first-parent", "--name-status", "--relative",
               "-M100%" if partial else "-M50%", "-l400", "--no-color", "--no-ext-diff", "--no-show-signature",
               "--encoding=UTF-8", "-z", "--format=%x01%x01%H%x00%P%x00%B%x00", *which, "--")
    commits: dict[str, _Commit] = {}
    for record in out.decode("utf-8", "replace")[2:].split("\0\x01\x01"):
        if record.count("\0") < 2:
            continue  # nothing to read
        sha, parents, message, *rest = record.split("\0")
        fields = iter(rest)
        edits = []
        for letter in fields:
            if letter := letter.strip("\n"):
                old = next(fields) if letter[0] in "RC" else ""
                edits.append((letter[0], next(fields), old))
        commits[sha] = _Commit(parents.split(), _said(message), edits)
    return commits


def is_cut_short(repo: str) -> bool:
    """Whether this is a clone without its older commits."""
    return _git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"


def read_history(repo: str, known: set[str], *, max_commits: int = MAX_COMMITS,
                 max_files: int = MAX_FILES) -> History:
    """What led to the commit checked out in ``repo``, about the ``known``
    files. Empty where there is no history to read."""
    commits = _log(repo, max_commits, "HEAD", "--first-parent")
    history = History()
    main = list(commits)
    if any(len(c.parents) > 1 and not c.text for c in commits.values()):
        # Merged by hand: what was meant is in the commits merged.
        commits = _log(repo, max_commits, "HEAD", *(f"^{p}" for p in commits[main[-1]].parents[:1])) | commits
    seen = set(main)
    # Lines of commits still to tell, the next one last, each with the files
    # of today by the names they had at that point.
    todo: list[tuple[list[str], dict[str, str | None]]] = [(main[::-1], {path: path for path in known})]
    # Branches merged, by the commit they started from: a name on a branch is
    # that of its start, even if the main line has renamed the file since.
    merged: dict[str, list[tuple[list[str], dict[str, str | None]]]] = {}
    while todo or merged:
        if not todo:  # started before the commits read
            todo = merged.pop(next(iter(merged)))
        line, names = todo[-1]
        if not line:
            todo.pop()
            continue
        if branches := merged.pop(line[-1], None):
            now = {path: today for path, today in names.items() if today}
            todo += [(branch, {**there, **now}) for branch, there in branches]
            continue
        sha = line.pop()
        commit = commits[sha]
        broad = len(commit.edits) > max_files
        # Without a parent it is the first commit, or where a shallow clone
        # ends, and adds everything there is.
        if commit.parents and commit.text:
            history.broad += broad
        if commit.parents and commit.text and not broad:
            placed = {names.get(path) for _, path, _ in commit.edits}
            history.lost += sum(not names.get(path) for _, path, _ in commit.edits)
            if found := sorted(filter(None, placed)):
                history.changes.append(Change(sha, commit.text.partition("\n")[0], commit.text, tuple(found)))
        elif not commit.text:
            for side in commit.parents[1:]:
                branch = []
                while side in commits and side not in seen:
                    seen.add(side)
                    branch.append(side)
                    side = next(iter(commits[side].parents), "")
                if branch:
                    merged.setdefault(side, []).append((branch[::-1], dict(names)))
        # Before this commit a new name stood for nothing, or for another file.
        before = {old: names.get(path) for letter, path, old in commit.edits if letter == "R"}
        names.update((path, None) for letter, path, _ in commit.edits if letter in "ACDR")
        names.update(before)
    order = {sha: number for number, sha in enumerate(commits)}
    history.changes.sort(key=lambda change: order[change.sha])
    return history


def nearest(files: dict[str, FileInfo], history: History, title: str,
            limit: int) -> dict[str, list[Change]]:
    """The first ``limit`` files, each with the changes that speak for it.

    A change counts by the square of its score (BM25), shared among the code
    files it touched: ten vague matches do not outweigh a good one.
    """
    wanted = set(tokenize(title))
    said = [Counter(tokenize(change.text)) for change in history.changes]
    have = Counter(word for words in said for word in words if word in wanted)
    mean = sum(words.total() for words in said) / max(1, len(said)) or 1.0
    scores = []
    for number, words in enumerate(said):
        # Sorted: the sum of floats depends on the order.
        score = sum(
            math.log(1 + (len(said) - have[word] + 0.5) / (have[word] + 0.5))
            * words[word] * 2.2 / (words[word] + 1.2 * (0.5 + 0.5 * words.total() / mean))
            for word in sorted(wanted & words.keys()))
        if score:
            scores.append((-round(score, 9), number))
    found: dict[str, float] = defaultdict(float)
    why: dict[str, list[Change]] = defaultdict(list)
    for score, number in sorted(scores)[:_NEAREST]:
        change = history.changes[number]
        paths = [path for path in change.files if files[path].is_code and not is_test_path(path)]
        for path in paths:
            found[path] += score * score / len(paths)
            why[path].append(change)
    best = sorted(found, key=lambda path: (-round(found[path], 6), path))[:limit]
    return {path: why[path][:_NAMED] for path in best}
