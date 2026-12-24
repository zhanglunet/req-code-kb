"""Import observed test results into a snapshot (docs/atom-index.md).

Reads JUnit XML as pytest and other tools write it. Such a report names
neither the commit nor, usually, the Python version, so both have to be
given; a report for another commit than the snapshot's is refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from .atoms import FORMAT_VERSION, SnapshotError, _connect, _is_locked, _locked

OUTCOMES = ("passed", "failed", "error", "skipped", "xfailed")
_MAX_DETAIL = 200


@dataclass
class Case:
    classname: str
    name: str
    outcome: str
    detail: str | None


class _NoDoctype(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        # Entities declared there can expand without bound.
        raise SnapshotError("报告里有 DOCTYPE 声明，未导入。")


def read_junit(raw: bytes) -> list[Case]:
    try:
        root = ET.fromstring(raw, ET.XMLParser(target=_NoDoctype()))
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise SnapshotError(f"报告不是有效的 XML：{exc}") from exc
    if root.tag not in ("testsuites", "testsuite"):
        raise SnapshotError("报告不是 JUnit XML 格式。")
    cases = []
    for case in root.iter("testcase"):
        problems = {child.tag: child for child in reversed(case)}
        tag = next((t for t in ("error", "failure", "skipped") if t in problems), None)
        outcome = {None: "passed", "failure": "failed"}.get(tag, tag)
        detail = None
        if tag:
            if problems[tag].get("type") == "pytest.xfail":
                outcome = "xfailed"
            lines = (problems[tag].get("message") or "").strip().splitlines()
            detail = lines[0][:_MAX_DETAIL] if lines else None
        cases.append(Case(case.get("classname") or "", case.get("name") or "",
                          outcome, detail))
    return cases


def import_results(db_path: str, report_path: str, *, commit: str, root: str = ".",
                   runtime: str | None = None) -> Counter:
    """Store a report's cases; returns their outcomes, plus ``unmatched``.

    ``root`` is the directory the tests ran in, relative to the top of
    the repository: class names in the report start from there. The
    same file imported again replaces its earlier import.
    """
    try:
        with open(report_path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SnapshotError(f"读不了报告 {report_path}：{exc.strerror}") from exc
    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
        raise SnapshotError("请给出运行测试时的提交号（至少 7 位），不能用分支名。")
    cases = read_junit(raw)
    if not cases:
        raise SnapshotError("报告里没有测试用例，未导入。")
    if not os.path.isfile(db_path):
        raise SnapshotError(f"找不到原子索引 {db_path}，请先运行 reqkb snapshot。")
    prefix = "" if root in ("", ".") else root.strip("/").removeprefix("./") + "/"
    connection = _connect(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            info = {key: json.loads(value) for key, value in
                    connection.execute("SELECT key, value FROM meta")}
        except sqlite3.OperationalError:
            info = {}
        if info.get("format") != FORMAT_VERSION:
            raise SnapshotError(f"{db_path} 的格式版本不同，请重新运行 reqkb snapshot。")
        if not info["commit"].startswith(commit.lower()):
            raise SnapshotError(f"报告的提交是 {commit}，快照的提交是 {info['commit'][:12]}，"
                                "两者不同，未导入。")
        tests: dict[str, list[int]] = {}
        for number, path, qualname in connection.execute(
                "SELECT n, path, qualname FROM atoms WHERE kind = 'test'"):
            if path.startswith(prefix):
                module = path[len(prefix):].removesuffix(".py").replace("/", ".")
                tests.setdefault(f"{module}.{qualname}", []).append(number)

        digest = hashlib.sha256(raw).hexdigest()
        for number, in connection.execute(
                "SELECT n FROM reports WHERE sha256 = ?", (digest,)).fetchall():
            connection.execute("DELETE FROM results WHERE report = ?", (number,))
            connection.execute("DELETE FROM reports WHERE n = ?", (number,))
        report = connection.execute(
            "INSERT INTO reports (sha256, name, root, runtime, imported_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (digest, os.path.basename(report_path), prefix.rstrip("/") or ".", runtime,
             datetime.now(timezone.utc).isoformat(timespec="seconds"))).lastrowid
        counts: Counter = Counter()
        rows, seen = [], set()
        for case in cases:
            # "test_x[value]" is one case of the parametrized test_x.
            function = case.name.partition("[")[0]
            matches = tests.get(f"{case.classname}.{function}", [])
            # Of definitions with one name, which one ran is unknown.
            test = matches[0] if len(matches) == 1 else None
            counts[case.outcome] += 1
            counts["unmatched"] += test is None
            seen.add(test)
            rows.append((report, test, f"{case.classname}.{case.name}".lstrip("."),
                         case.outcome, case.detail))
        connection.executemany("INSERT INTO results VALUES (?, ?, ?, ?, ?)", rows)
        _update_missing(connection)
        connection.execute("COMMIT")
        counts["tests"] = len(seen - {None})
        return counts
    except sqlite3.OperationalError as exc:
        if _is_locked(exc):
            raise _locked(db_path) from exc
        raise
    finally:
        connection.close()  # rolls back whatever was not committed


def _update_missing(connection: sqlite3.Connection) -> None:
    observed = {number: runtime for number, runtime in connection.execute(
        "SELECT test, max(runtime) FROM results JOIN reports ON reports.n = report"
        " WHERE test IS NOT NULL GROUP BY test")}
    updates = []
    for number, missing in connection.execute(
            "SELECT n, missing FROM atoms WHERE kind = 'test'").fetchall():
        kept = [name for name in json.loads(missing) if name not in ("runtime", "result")]
        if observed.get(number) is None:
            kept.append("runtime")
        if number not in observed:
            kept.append("result")
        updates.append((json.dumps(kept), number))
    connection.executemany("UPDATE atoms SET missing = ? WHERE n = ?", updates)
