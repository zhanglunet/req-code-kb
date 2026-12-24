"""Everything a snapshot knows about one definition, within a budget.

Starting from a function, class or command: its code, what it uses,
what uses it, the tests that reach it and the documents that name it.
Each piece keeps its place in the commit. Relations follow imports
(testlinks.py). What rests on a name alone is listed apart as
unconfirmed, and what was not found is named (docs/evidence.md).
"""

from __future__ import annotations

import os
import re

from .atoms import DOCUMENT, IMPLEMENTATION, INTERFACE, TEST, Snapshot, SnapshotError
from .parse import _path_rank
from .results import OUTCOMES
from .retrieve import _BACKTICK_RE, _FENCE_RUN_RE
from .verify import COMMANDS as _COMMANDS, Reviews, Verifier, is_verifiable

DEFAULT_BUDGET, MIN_BUDGET = 4000, 500
MAX_DEPTH = 3
_SUBJECT_LINES, _EXCERPT_LINES = 160, 40
_SHOWN_CANDIDATES = 3
# Related items by role, in the order they are shown; most of each.
ROLES = {"member": 20, "test": 10, "uses": 15, "used_by": 10, "document": 5}
_VIA_ORDER = ("call", "base", "helper", "reference", "decorator")


def choose(snapshot: Snapshot, query: str) -> list[dict]:
    """Atoms an id or exact name may mean; a command and the function
    behind it count once."""
    if atom := snapshot.atom(query):
        return [atom]
    found = [a for a in snapshot.named(query) if not a["details"].get("overload")]
    if exact := [a for a in found if a["qualname"] == query]:
        found = exact
    functions = {a["implementation"] for a in found if a["type"] in _COMMANDS}
    return [a for a in found if a["id"] not in functions]


def gather(snapshot: Snapshot, atom: dict, *, budget: int = DEFAULT_BUDGET,
           depth: int = 1, reviews: Reviews | None = None) -> dict:
    """Evidence about ``atom`` whose text, as ``render`` writes it, takes
    at most ``budget`` tokens. ``depth`` limits how many uses away a
    related definition may be."""
    if budget < MIN_BUDGET:
        raise SnapshotError(f"预算至少要 {MIN_BUDGET} tokens。")
    if not 0 <= depth <= MAX_DEPTH:
        raise SnapshotError(f"关系深度只能是 0 到 {MAX_DEPTH}。")
    subject = _subject(snapshot, atom)
    members = [m for a in subject for m in snapshot.members(a)] \
        if atom["kind"] != DOCUMENT else []
    ids = {a["id"]: a for a in [*subject, *members]}
    found = {
        "member": [_item(m) for m in members if m["kind"] != TEST],
        "test": _tests(snapshot, ids),
        "uses": _walk(snapshot, ids, depth, forward=True),
        "used_by": _walk(snapshot, ids, depth, forward=False),
        "document": _documents(snapshot, subject[0]),
    }
    unconfirmed, outside, dynamic = _unconfirmed(
        snapshot, [i for i, a in ids.items() if a["kind"] != INTERFACE])
    result = {
        "repo": snapshot.info["repo"], "commit": snapshot.info["commit"],
        "budget": budget, "depth": depth,
        "status": Verifier(snapshot, reviews).status(subject[-1]).text()
        if is_verifiable(subject[-1]) else None,
        "subject": [_item(a) for a in subject],
        **{role: [] for role in ROLES}, "unconfirmed": [],
        "total": {**{role: len(items) for role, items in found.items()},
                  "unconfirmed": len(unconfirmed)},
        "missing": _missing(subject, found, depth),
        "outside_calls": outside, "dynamic_calls": dynamic,
        "files": {a["path"]: f for a in subject
                  if (f := snapshot.file(a["path"]))["status"] != "ok"},
    }
    if (least := tokens(render(result))) > budget:
        raise SnapshotError(f"预算放不下这个条目的编号和位置，至少要 {least} tokens。")
    _fill(snapshot, result, found, unconfirmed)
    return result


def _item(atom: dict, **relation) -> dict:
    return {**atom, "excerpt": None, **relation}


def _subject(snapshot: Snapshot, atom: dict) -> list[dict]:
    """The atom, with the other half of a command and its function."""
    if atom["type"] in _COMMANDS and atom["implementation"]:
        return [atom, snapshot.atom(atom["implementation"])]
    if atom["kind"] == IMPLEMENTATION:
        return [*(i for i in snapshot.interfaces(atom["id"]) if i["type"] in _COMMANDS), atom]
    return [atom]


def _best(items: list[dict], *, forward: bool = False) -> list[dict]:
    """One item per atom: the nearest, most certain and direct relation.
    Used atoms go in the order of use, users by path."""
    items.sort(key=lambda i: (i["depth"], i["candidates"] > 1, _VIA_ORDER.index(i["via"]),
                              i["line"] if forward else _path_rank(i["path"]),
                              i["start_line"], i["line"]))
    kept: dict[str, dict] = {}
    for item in items:
        kept.setdefault(item["id"], item)
    # A command stands behind its function, which is linked as well.
    return [item for item in kept.values()
            if item["type"] not in _COMMANDS or item["implementation"] not in kept]


def _tests(snapshot: Snapshot, ids: dict[str, dict]) -> list[dict]:
    tests = _best([_item(snapshot.atom(link["source"]), depth=1, **_relation(link))
                   for link in snapshot.uses(ids, forward=False) if link["kind"] == TEST])
    for test in tests:
        test["outcomes"] = {}
        for result in snapshot.results(test["id"]):
            outcomes = test["outcomes"]
            outcomes[result["outcome"]] = outcomes.get(result["outcome"], 0) + 1
    # A test of few things says more about each of them.
    width = {t["id"]: len(snapshot.uses([t["id"]], forward=True)) for t in tests}
    return sorted(tests, key=lambda t: (t["candidates"] > 1, _VIA_ORDER.index(t["via"]),
                                        width[t["id"]]))


def _relation(link: dict) -> dict:
    return {key: link[key] for key in ("line", "via", "candidates", "source", "target")}


def _walk(snapshot: Snapshot, ids: dict[str, dict], depth: int, *, forward: bool) -> list[dict]:
    seen, frontier, found = set(ids), list(ids), []
    for step in range(1, depth + 1):
        level = []
        for link in snapshot.uses(frontier, forward=forward):
            other = link["target" if forward else "source"]
            if other not in seen and (forward or link["kind"] != TEST):
                level.append(_item(snapshot.atom(other), depth=step, **_relation(link)))
        level = _best(level, forward=forward)
        found += level
        seen |= {item["id"] for item in level}
        # Nothing certain follows from a relation that is not.
        frontier = [item["id"] for item in level if item["candidates"] == 1]
    return found


def _unconfirmed(snapshot: Snapshot, functions: list[str]) -> tuple[list[dict], int, int]:
    """Calls known by name only, with the definitions so named; then the
    number of names defined nowhere here, and of calls without a name."""
    names: dict[str, dict] = {}
    outside, dynamic = set(), 0
    for function in functions:
        for call in snapshot.calls(function):
            if call["name"] is None:
                dynamic += 1
            elif call["linked"]:
                continue
            elif call["candidates"] == 0:
                outside.add(call["name"])
            elif call["name"] not in names:
                names[call["name"]] = call
    found = [{"name": name, "path": call["path"], "line": call["line"],
              "count": call["candidates"],
              "candidates": [a["id"] for a in snapshot.candidates(call)][:_SHOWN_CANDIDATES]}
             for name, call in names.items()]
    return sorted(found, key=lambda c: (c["count"], c["line"])), len(outside), dynamic


def _documents(snapshot: Snapshot, atom: dict) -> list[dict]:
    """Sections naming the atom in code, whether or not they mean it."""
    owner, _, name = atom["qualname"].rpartition(".")
    if atom["kind"] in (DOCUMENT, TEST) or atom["type"] == "script" or len(name) < 3:
        return []
    if owner:
        if atom["type"] != "method" and atom["kind"] != INTERFACE:
            return []  # local to a function
        name = f"{owner.rpartition('.')[2]}.{name}"
    pattern = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
    hits: dict[str, dict] = {}
    for path, lines in snapshot.documents(name):
        sections = None
        for number in _code_lines(lines, pattern):
            sections = sections or snapshot.in_file(path)
            section = next((s for s in sections
                            if s["start_line"] <= number <= s["end_line"]), None)
            if section:
                hit = hits.setdefault(section["id"], _item(section, line=number, mentions=0))
                hit["mentions"] += 1
    home = atom["path"].split("/")[:-1]

    def shared(path: str) -> int:
        """Leading directories in common; one repository may hold many projects."""
        return len(os.path.commonprefix([home, path.split("/")[:-1]]))

    return sorted(hits.values(), key=lambda h: (
        not pattern.search(h["qualname"]), -shared(h["path"]), -h["mentions"], _path_rank(h["path"]), h["line"]))


def _code_lines(lines: list[str], pattern: re.Pattern) -> list[int]:
    """Lines with a match in a code span, a code block or a heading."""
    found, fence = [], ""
    for number, line in enumerate(lines, 1):
        run = _FENCE_RUN_RE.match(line)
        if run and not fence:
            fence = run[2]
        elif run and run[2].startswith(fence) and not run[3].strip():
            fence = ""
        text = line if fence or line.startswith("#") else " ".join(_BACKTICK_RE.findall(line))
        if pattern.search(text):
            found.append(number)
    return found


def _missing(subject: list[dict], found: dict, depth: int) -> list[str]:
    atom = subject[0]
    missing = [name for name in atom["missing"]
               if name not in ("tests", "implementations", "evidence_status")]
    if atom["kind"] in (IMPLEMENTATION, INTERFACE):
        missing += [name for name, role in (("tests", "test"), ("documents", "document"))
                    if not found[role]]
        if depth and not found["used_by"] and atom["type"] not in ("script", *_COMMANDS):
            missing.append("users")
        if found["test"] and not any(test["outcomes"] for test in found["test"]):
            missing.append("results")
    return missing


# --- fitting the budget -----------------------------------------------

def _fill(snapshot: Snapshot, result: dict, found: dict, unconfirmed: list[dict]) -> None:
    """Places first, for they are cheap and tell what there is; then
    code, a piece for each role in turn."""
    budget = result["budget"]

    def fits(limit: float = budget) -> bool:
        return tokens(render(result)) <= limit

    def excerpt(item: dict, focus: int | None, limit: float = budget,
                size: int = _EXCERPT_LINES) -> None:
        lines = snapshot.lines(item["path"])
        while size >= 5 and item["excerpt"] is None:
            item["excerpt"] = _excerpt(item, lines, focus, size)
            if not fits(limit):
                item["excerpt"] = None
                size //= 2

    for item in result["subject"]:
        # A command is part of its function's lines.
        if item["type"] not in _COMMANDS or not item["implementation"]:
            excerpt(item, None, budget / 2, _SUBJECT_LINES)
    room = tokens(render(result)) + (budget - tokens(render(result))) / 2
    waiting = {**{role: found[role][:most] for role, most in ROLES.items()},
               "unconfirmed": unconfirmed[:10]}
    for role, item in _in_turn(waiting):
        result[role].append(item)
        if not fits(room):
            result[role].pop()
    for role, item in _in_turn({role: list(result[role]) for role in
                                ("test", "uses", "used_by", "document")}):
        excerpt(item, None if role == "uses" else item["line"])


def _in_turn(queues: dict[str, list]) -> list[tuple[str, dict]]:
    return [(role, items[index]) for index in range(max(map(len, queues.values())))
            for role, items in queues.items() if index < len(items)]


def _excerpt(item: dict, lines: list[str], focus: int | None, size: int) -> dict:
    """Up to ``size`` lines of the atom: its start, or around ``focus``."""
    first, last = item["start_line"], item["end_line"]
    if focus is not None and last - first >= size:
        first = min(max(first, focus - size // 2), last - size + 1)
    last = min(last, first + size - 1)
    return {"start_line": first, "end_line": last,
            "text": "\n".join(lines[first - 1:last])}


def tokens(text: str) -> int:
    return -(-len(text) // 4)


# --- writing it down --------------------------------------------------

_TITLES = {"subject": "对象", "member": "成员", "test": "用到它的测试", "uses": "它用到的定义",
           "used_by": "用到它的代码", "document": "提到它的文档（按名字匹配，未核对）"}
_VIA = {"call": "调用", "base": "继承", "helper": "经辅助函数", "reference": "引用",
        "decorator": "用作装饰器"}
OUTCOME_NAMES = dict(zip(OUTCOMES, ("通过", "失败", "出错", "跳过", "预期失败")))
_FILE_REASONS = {"partial-parse": "部分语法无法识别", "undecodable": "编码无法识别"}
_MISSING = {
    "tests": "没找到用到它的测试（不等于没有测试）", "documents": "没找到提到它的文档",
    "users": "没找到用到它的代码（可能由框架或名字动态调用）",
    "results": "没有导入相关测试的运行结果", "target": "没找到这个测试用到的定义",
    "runtime": "不知道测试的运行时版本", "result": "没有这个测试的运行结果",
    "signature": "签名未知", "implementation": "没有对应的函数",
    "output": "命令的输出未知", "parent": "上级命令组未知", "parameters": "命令的参数可能不全",
    "name": "名称不能确定", "columns": "表的列可能不全", "default": "默认值未知"}


def render(result: dict) -> str:
    out = [f"# {_short(result['subject'][0]['qualname'])}",
           f"快照 {result['repo']}@{result['commit'][:12]}，预算 {result['budget']} tokens，"
           f"关系深度 {result['depth']}"]
    if result["status"]:
        out.append(f"验证状态：{_short(result['status'], 300)}")
    for role, title in _TITLES.items():
        items = result[role]
        total = result["total"].get(role, len(items))
        if not total:
            continue
        count = "" if role == "subject" else f"：{total} 个" + (
            f"，列出 {len(items)} 个" if len(items) < total else "")
        out += ["", f"## {title}{count}"]
        for item in items:
            out.append(_line(role, item))
            if item["excerpt"]:
                out += _code(item)
    if total := result["total"]["unconfirmed"]:
        shown = result["unconfirmed"]
        rest = f"，列出 {len(shown)} 个" if len(shown) < total else ""
        out += ["", f"## 待确认的调用（只有名字相同）：{total} 个{rest}"]
        for call in shown:
            more = f" 等 {call['count']} 个" if call["count"] > len(call["candidates"]) else ""
            out.append(f"- {call['name']}（{call['path']}#L{call['line']}）可能是："
                       + "、".join(call["candidates"]) + more)
    notes = [_MISSING.get(name, f"{name} 未知") for name in result["missing"]]
    notes += [f"{path} 没有完整读取（{_FILE_REASONS.get(file['reason'], file['reason'])}）"
              for path, file in result["files"].items()]
    if result["outside_calls"]:
        notes.append(f"调用的名字里有 {result['outside_calls']} 个在仓库内没有定义")
    if result["dynamic_calls"]:
        notes.append(f"{result['dynamic_calls']} 处调用运行时才知道名字")
    if notes:
        out += ["", "## 缺失与未知", *(f"- {note}" for note in notes)]
    return "\n".join(out) + "\n"


def _short(text: str, most: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else text[:most] + "…"


def _line(role: str, item: dict) -> str:
    notes = []
    if role in ("test", "used_by"):
        notes.append(f"第 {item['line']} 行{_VIA[item['via']]}")
    elif role == "uses":
        notes.append(f"{_VIA[item['via']]}于第 {item['line']} 行")
    elif role == "document":
        notes.append(f"第 {item['line']} 行，共 {item['mentions']} 处")
    if item.get("depth", 1) > 1:
        notes.append(f"第 {item['depth']} 层，经 "
                     f"{item['source' if role == 'uses' else 'target']}")
    if item.get("candidates", 1) > 1:
        notes.append(f"{item['candidates']} 个同名定义之一")
    if role == "test" and item["outcomes"]:
        notes.append("、".join(f"{OUTCOME_NAMES[name]} {count}"
                              for name, count in item["outcomes"].items()))
    note = f"（{'；'.join(notes)}）" if notes else ""
    return (f"- {_short(item['signature'] or item['qualname'])}{note}\n"
            f"  {item['path']}#L{item['start_line']}-L{item['end_line']}  {item['id']}")


def _code(item: dict) -> list[str]:
    excerpt = item["excerpt"]
    runs = re.findall(r"`{3,}", excerpt["text"])
    fence = "`" * max([3, *(len(run) + 1 for run in runs)])
    whole = (excerpt["start_line"], excerpt["end_line"]) == (item["start_line"], item["end_line"])
    part = [] if whole else [f"  摘录 L{excerpt['start_line']}-L{excerpt['end_line']}："]
    return [*part, fence + item["language"], excerpt["text"], fence]
