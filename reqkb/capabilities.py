"""Finding what a repository can do from one sentence (docs/evidence.md).

A capability is a top-level function or class, or a table, stood for by
the part of it that fits the question best. Ranking compares words
only (BM25); no model and no network. The answer is a short list with
summary, entry points and tests, from which evidence.py goes on.
"""

from __future__ import annotations

import ast
import math
import re
import textwrap

from .atoms import INTERFACE, TEST, Snapshot, SnapshotError
from .evidence import OUTCOME_NAMES, _documents, _short, _subject, _tests, _walk
from .retrieve import tokenize
from .verify import Reviews, Verifier
from .words import is_test_path

DEFAULT_LIMIT, MAX_LIMIT = 5, 20
_K1, _B = 1.2, 0.35  # BM25: how soon repeating a word stops counting; length penalty
_NAMED = 4.0  # added when the question writes out the very name
_MEMBERS, _ENTRIES = 3, 3  # shown per capability
_ENTRY_DEPTH = 3


def search(snapshot: Snapshot, question: str, *, limit: int = DEFAULT_LIMIT,
           reviews: Reviews | None = None) -> dict:
    if not 1 <= limit <= MAX_LIMIT:
        raise SnapshotError(f"数量只能是 1 到 {MAX_LIMIT}。")
    words = list(dict.fromkeys(tokenize(question)))
    if not words:
        raise SnapshotError("问题里没有可以用来查找的词。")
    ranked, matched, unknown = rank(snapshot, question)
    verifier = Verifier(snapshot, reviews)
    return {
        "repo": snapshot.info["repo"], "commit": snapshot.info["commit"],
        "question": question, "words": words, "unknown": unknown, "total": len(ranked),
        "found": [_describe(snapshot, verifier, numbers[:_MEMBERS], matched[numbers[0]])
                  for _, numbers in ranked[:limit]],
    }


def rank(index, question: str) -> tuple[
        list[tuple[tuple[str, str], list[int]]], dict[int, list[str]], list[str]]:
    """Capabilities, best first: (path, name) and the numbers of their
    fitting parts, best first; the words each number matched; and the
    words found nowhere. ``index`` is a Snapshot, or ``topic.Words``."""
    count, mean = index.word_stats()
    scores: dict[int, float] = {}
    matched: dict[int, list[str]] = {}
    unknown = []
    for word in dict.fromkeys(tokenize(question)):
        entries = index.word_entries(word)
        if not entries:
            unknown.append(word)
            continue
        rarity = math.log(1 + (count - len(entries) + 0.5) / (len(entries) + 0.5))
        for number, weight, length in entries:
            penalty = _K1 * (1 - _B + _B * length / mean)
            scores[number] = scores.get(number, 0.0) \
                + rarity * weight * (_K1 + 1) / (weight + penalty)
            matched.setdefault(number, []).append(word)
    places = index.places(scores)
    named = _identifiers(question)
    groups: dict[tuple[str, str], list[tuple[float, int]]] = {}
    for number, (path, qualname, kind) in places.items():
        owner, _, name = qualname.rpartition(".")
        score = scores[number] + _NAMED * (name in named) \
            + _NAMED / 2 * (owner.rpartition(".")[2] in named)
        # What precedes the dot is a schema for a table, not its whole.
        whole = qualname if kind == INTERFACE else qualname.partition(".")[0]
        groups.setdefault((path, whole), []).append((-score, number))
    ranked = sorted((sorted(members), key) for key, members in groups.items())
    return ([(key, [number for _, number in members]) for members, key in ranked],
            matched, unknown)


def _identifiers(question: str) -> set[str]:
    """Names written as in code: quoted, dotted, called or in a style
    that prose does not use."""
    found = {part for span in re.findall(r"`([^`]+)`", question)
             for part in re.findall(r"\w+", span)}
    for match in re.finditer(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(\()?", question):
        parts = match[0].rstrip("(").split(".")
        if len(parts) > 1 or match[1] or "_" in parts[0].strip("_") \
                or re.search(r"[a-z][A-Z]", parts[0]):
            found |= set(parts)
    return found


def _describe(snapshot: Snapshot, verifier: Verifier, numbers: list[int],
              matched: list[str]) -> dict:
    atom, *others = snapshot.atoms_numbered(numbers)
    subject = _subject(snapshot, atom)
    ids = {a["id"]: a for a in [*subject, *snapshot.members(atom)]}
    # Ways in: commands whose function leads here through certain uses.
    commands = {a["id"]: a for a in subject if a["type"] in ("command", "group")}
    users = _walk(snapshot, ids, _ENTRY_DEPTH, forward=False)
    for user in users:
        if user["via"] != "decorator" and user["candidates"] == 1 \
                and not is_test_path(user["path"]):
            commands |= {i["id"]: i for i in snapshot.interfaces(user["id"])
                         if i["type"] in ("command", "group")}
    linked = _tests(snapshot, ids)
    tests = [t for t in linked if t["candidates"] == 1]
    reaching = {link["source"] for link in snapshot.uses(
        [u["id"] for u in users if u["candidates"] == 1], forward=False)
        if link["kind"] == TEST and link["candidates"] == 1} - {t["id"] for t in tests}
    unsure = {t["id"] for t in linked if t["candidates"] > 1} - reaching
    outcomes: dict[str, int] = {}
    for test in tests:
        for name, number in test["outcomes"].items():
            outcomes[name] = outcomes.get(name, 0) + number
    return {**atom, "summary": _summary(snapshot, atom), "matched": matched,
            "others": others, "entry_count": len(commands), "status": verifier.status(atom),
            "entries": list(commands.values())[:_ENTRIES],
            "tests": len(tests), "indirect_tests": len(reaching),
            "unsure_tests": len(unsure), "outcomes": outcomes,
            "documents": _documents(snapshot, subject[0]),
            "namesakes": _namesakes(snapshot, atom)}


def _namesakes(snapshot: Snapshot, atom: dict) -> int:
    """Other definitions that a document naming this one may mean."""
    if "." in atom["qualname"]:
        tail = ".".join(atom["qualname"].split(".")[-2:])
        return sum(1 for other in snapshot.named(atom["name"])
                   if other["kind"] == atom["kind"] and not other["details"].get("overload")
                   and other["id"] != atom["id"]
                   and ("." + other["qualname"]).endswith("." + tail))
    return sum(1 for other in snapshot.named(atom["name"])
               if other["kind"] == atom["kind"] and other["id"] != atom["id"]
               and "." not in other["qualname"] and not other["details"].get("overload"))


def _summary(snapshot: Snapshot, atom: dict) -> str | None:
    """First paragraph of the docstring."""
    if atom["language"] != "python":
        return None
    lines = snapshot.lines(atom["path"])[atom["start_line"] - 1:atom["end_line"]]
    try:
        text = ast.get_docstring(ast.parse(textwrap.dedent("\n".join(lines))).body[0])
    except (SyntaxError, ValueError, IndexError, TypeError, RecursionError, MemoryError):
        return None
    return _short(re.split(r"\n\s*\n", text)[0]) if text else None


def render(result: dict) -> str:
    found, total = result["found"], result["total"]
    out = [f"快照 {result['repo']}@{result['commit'][:12]}：{_short(result['question'])}",
           f"有词匹配的能力 {total} 个" + (f"，列出最接近的 {len(found)} 个" if total else "")]
    if result["unknown"]:
        out.append(f"索引里没有的词：{_words(result['unknown'])}")
    for rank, item in enumerate(found, 1):
        out += ["", f"{rank}. {_short(item['signature'] or item['qualname'])}",
                f"   {item['path']}#L{item['start_line']}-L{item['end_line']}  {item['id']}",
                f"   匹配的词：{_words(item['matched'])}"
                f"（{len(item['matched'])}/{len(result['words'])}）"]
        if item["summary"]:
            out.append(f"   摘要：{item['summary']}")
        if item["others"]:
            out.append("   同属一处：" + "、".join(o["qualname"] for o in item["others"]))
        more = f" 等 {item['entry_count']} 个" if item["entry_count"] > len(item["entries"]) else ""
        out.append("   命令入口：" + ("、".join(e["signature"] or e["name"]
                                          for e in item["entries"]) + more or "没找到"))
        runs = "，".join(f"{OUTCOME_NAMES[name]} {count}"
                        for name, count in item["outcomes"].items())
        tests = [f"{item['tests']} 个直接用到" + (f"（运行结果 {runs}）" if runs else "")] \
            if item["tests"] else []
        if item["indirect_tests"]:
            tests.append(f"{item['indirect_tests']} 个只经由用到它的代码")
        if item["unsure_tests"]:
            tests.append(f"{item['unsure_tests']} 个用到同名定义之一，不确定是不是它")
        out.append("   测试：" + ("，".join(tests) or "没找到"))
        out.append(f"   验证状态：{_short(item['status'].text(), 300)}")
        documents = item["documents"]
        unsure = f"（另有 {item['namesakes']} 个同名定义，未区分）" if item["namesakes"] else ""
        out.append(f"   文档：{len(documents)} 处提到{unsure}，如 {_short(documents[0]['qualname'], 80)}"
                   if documents else "   文档：没找到")
    if not found:
        out.append("请换成代码、注释或文档里会出现的说法，例如代码是英文时用英文提问。")
    else:
        out += ["", "排序只看用词，未核对含义。选定后取证据：reqkb evidence --q <编号>"]
    return "\n".join(out) + "\n"


def _words(words: list[str]) -> str:
    # Chinese is indexed by characters and pairs; the pairs tell enough.
    shown = [w.removeprefix("zh_") for w in words
             if not (w.startswith("zh_") and len(w) == 4
                     and any(w[3] in o[3:] for o in words if o.startswith("zh_") and len(o) > 4))]
    return "、".join(shown)
