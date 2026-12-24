"""How far a definition is verified (docs/verification.md).

Verified takes a test that ran it and passed, or a person's review of
the code as it is now. Reviews are kept beside the snapshot, not in it:
they outlive a rebuild, and lapse when the reviewed text changes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .atoms import DOCUMENT, INTERFACE, TEST, Snapshot, SnapshotError

COMMANDS = ("command", "group")
VERDICTS = ("confirmed", "wrong")
STATES = {"verified": "已验证", "partial": "部分已验证", "unverified": "未验证",
          "failing": "测试没通过", "disputed": "人工审核认为有误"}
_FAILED = ("failed", "error")


@dataclass
class Status:
    state: str
    basis: list[str] = field(default_factory=list)
    gap: str | None = None  # for unverified: tests or results

    def text(self) -> str:
        return STATES[self.state] + (f"：{'；'.join(self.basis)}" if self.basis else "")


# --- reviews ----------------------------------------------------------

class Reviews:
    """The last review of each id, for one repository."""

    def __init__(self, path: str | None, repo: str) -> None:
        self.latest: dict[str, dict] = {}
        self.elsewhere = 0  # reviews of other repositories
        if path is None or not os.path.exists(path):
            return
        with open(path, encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    known = entry["verdict"] in VERDICTS and all(
                        isinstance(entry[key], str) for key in
                        ("id", "repo", "fingerprint", "commit", "by", "at", "note"))
                except (ValueError, KeyError, TypeError):
                    known = False
                if not known:
                    raise SnapshotError(f"{path} 第 {number} 行不是有效的审核记录。")
                if entry["repo"] == repo:
                    self.latest[entry["id"]] = entry
                else:
                    self.elsewhere += 1


def record(path: str, snapshot: Snapshot, item: str, mark: str, verdict: str,
           by: str, note: str) -> dict:
    """Append a review of ``item`` as it is now, told by ``mark``."""
    if verdict not in VERDICTS:
        raise SnapshotError(f"结论只能是 {' 或 '.join(VERDICTS)}。")
    by, note = " ".join(by.split()), " ".join(note.split())
    if not by:
        raise SnapshotError("请写明是谁审核的。")
    if verdict == "wrong" and not note:
        raise SnapshotError("认为有误时，请用 --note 说明哪里不对。")
    Reviews(path, "")  # refuses to add to a file it cannot read back
    entry = {"id": item, "repo": snapshot.info["repo"], "commit": snapshot.info["commit"],
             "fingerprint": mark, "verdict": verdict, "by": by, "note": note,
             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def digest(*texts: str) -> str:
    return hashlib.sha256(json.dumps(texts, ensure_ascii=False).encode("utf-8")).hexdigest()


def reviewed_atom(snapshot: Snapshot, atom: dict) -> dict:
    """The function stands for its commands."""
    if atom["type"] in COMMANDS:
        return snapshot.atom(atom["implementation"])
    return atom


def fingerprint(snapshot: Snapshot, atom: dict, lines: list[str] | None = None) -> str:
    """Changes with the text of a definition, decorators included."""
    lines = snapshot.lines(atom["path"]) if lines is None else lines
    return digest("\n".join(lines[atom["start_line"] - 1:atom["end_line"]]))


# --- status -----------------------------------------------------------

class Verifier:
    """Tells the status of definitions, commands and tables."""

    def __init__(self, snapshot: Snapshot, reviews: Reviews | None = None) -> None:
        self.snapshot = snapshot
        self.reviews = reviews or Reviews(None, "")
        self._runs: dict[str, list[dict]] | None = None
        self._lines: dict[str, list[str]] = {}

    def preload(self) -> None:
        """Read all test links at once, for asking about many atoms."""
        self._runs = {}
        for run in self.snapshot.runs():
            self._runs.setdefault(run["target"], []).append(run)

    def lines(self, path: str) -> list[str]:
        if path not in self._lines:
            self._lines[path] = self.snapshot.lines(path)
        return self._lines[path]

    def review(self, atom: dict) -> tuple[dict | None, bool]:
        """The last review, and whether it is of the present text."""
        entry = self.reviews.latest.get(atom["id"])
        return entry, bool(entry) and \
            entry["fingerprint"] == fingerprint(self.snapshot, atom, self.lines(atom["path"]))

    def status(self, atom: dict) -> Status:
        if atom["kind"] in (TEST, DOCUMENT):
            raise ValueError("only definitions, commands and tables have a status")
        atom = reviewed_atom(self.snapshot, atom)
        entry, current = self.review(atom)
        by = f"{entry['by']} 于 {entry['at'][:10]} " if entry else ""
        if entry and current and entry["verdict"] == "wrong":
            return Status("disputed", [f"{by}审核：{entry['note']}"])
        status = self._observed(atom)
        if entry and not current:
            status.basis.append(f"{by}审核过，但之后代码改过，审核已失效")
        elif entry and status.state != "failing":
            basis = status.basis if status.state == "verified" else []
            status = Status("verified", [*basis, f"{by}审核确认"])
        return status

    def _observed(self, atom: dict) -> Status:
        if atom["type"] == "class":
            parts = [m for m in self.snapshot.members(atom)
                     if m["type"] == "method" and m["kind"] != TEST
                     and not m["name"].startswith("_")
                     and m["qualname"].count(".") == atom["qualname"].count(".") + 1
                     and not m["details"].get("overload")]
            if parts:
                return self._of_class(atom, parts)
        return self._of_runs(atom)

    def _of_class(self, atom: dict, parts: list[dict]) -> Status:
        found = [self.status(part) for part in parts]
        states = Counter(status.state for status in found)
        basis = [f"{len(parts)} 个公开方法中 {states['verified']} 个已验证"]
        if states["disputed"]:
            return Status("disputed", [*basis, f"{states['disputed']} 个被认为有误"])
        if states["failing"] or self._of_runs(atom).state == "failing":
            return Status("failing", [*basis, f"{states['failing']} 个的测试没通过"])
        if states["verified"] == len(parts):
            return Status("verified", basis)
        if states["verified"] or self._of_runs(atom).state == "verified":
            return Status("partial", basis)
        waiting = any(status.gap == "results" for status in found)
        return Status("unverified", basis, "results" if waiting else "tests")

    def _of_runs(self, atom: dict) -> Status:
        runs = self._runs.get(atom["id"], []) if self._runs is not None \
            else self.snapshot.runs(atom["id"])
        runs = [run for run in runs if self._executes(atom, run)]
        failed = [run for run in runs if any(name in run["outcomes"] for name in _FAILED)]
        passed = [run for run in runs if "passed" in run["outcomes"]]
        if failed:
            return Status("failing", [f"{len(runs)} 个调用它的测试中 {len(failed)} 个没通过，"
                                      f"如 {failed[0]['test']}"])
        if passed:
            return Status("verified", [f"{len(passed)} 个调用它的测试通过"])
        if not runs:
            return Status("unverified", ["没找到直接调用它的测试"], "tests")
        if any(run["outcomes"] for run in runs):
            return Status("unverified", [f"{len(runs)} 个调用它的测试都没有真正跑完"], "results")
        return Status("unverified", [f"{len(runs)} 个调用它的测试没有运行结果"], "results")

    def _executes(self, atom: dict, run: dict) -> bool:
        """Whether the test runs the atom rather than only names it. A
        command is named to ``CliRunner.invoke``; a property is read."""
        if run["via"] in ("call", "helper") or run["command"]:
            return True
        if atom["type"] != "method":
            return False
        for line in self.lines(atom["path"])[atom["start_line"] - 1:atom["end_line"]]:
            if not line.strip().startswith("@"):
                return False  # past the decorators
            if re.search(r"property\b", line):
                return True
        return False


def is_verifiable(atom: dict) -> bool:
    return atom["kind"] not in (TEST, DOCUMENT) and atom["type"] != "environment" \
        and (atom["kind"] == INTERFACE or atom["type"] in ("function", "class", "method"))
