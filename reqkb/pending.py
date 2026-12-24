"""What a person should look at (docs/verification.md).

Reviews that no longer hold, tests that fail, documents and old
requirement pages naming what the code does not have, and commands
and documented definitions that nothing verifies.

A document is held against the code only where the answer is certain:
``Class.name`` of the one class so named whose bases are all known, and
``package.name`` of a package without ``import *``. What such a name
means is still for a person to say, so nothing here is called wrong.
"""

from __future__ import annotations

import abc
import ast
import builtins
import os
import re
import typing
from collections.abc import Iterator

from .atoms import DOCUMENT, IMPLEMENTATION, Snapshot, SnapshotError
from .evidence import _BACKTICK_RE, _FENCE_RUN_RE, _short, choose
from .verify import (
    COMMANDS, Reviews, Verifier, digest, fingerprint, is_verifiable, reviewed_atom)
from .words import is_test_path

REASONS = {
    "disputed": "人工审核认为有误",
    "lapsed": "审核已失效",
    "failing": "测试没通过",
    "mismatch": "说明与代码不一致",
    "history": "历史需求与代码不一致",
    "untested": "有说明或是命令，但没有验证",
}
DEFAULT_LIMIT = 10
_PLAIN_BASES = {"ABC": abc.ABC, "Generic": typing.Generic, "Protocol": typing.Protocol}
_CHANGELOG_RE = re.compile(r"(?i)^(change|history|news|release|whatsnew|upgrad|migrat)")
_EXTENSIONS = {"c", "cfg", "cpp", "css", "csv", "db", "exe", "gz", "h", "html", "ini", "ipynb",
               "jpg", "js", "json", "lock", "log", "md", "pdf", "png", "py", "pyi", "rst", "sh",
               "sql", "sqlite", "svg", "toml", "ts", "txt", "xml", "yaml", "yml", "zip"}
_NAME_RE = re.compile(r"[~!]?((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*)(?:\([^()]*\))?")


def collect(snapshot: Snapshot, reviews: Reviews, kb: str | None = None) -> dict:
    """Items by reason, those most worth a look first. An item has
    ``id``, ``path``, ``line`` and ``why``."""
    verifier = Verifier(snapshot, reviews)
    verifier.preload()
    found: dict[str, list[dict]] = {reason: [] for reason in REASONS}
    names = _Names(snapshot)
    mentions: dict[str, int] = {}

    documents = _document_items(snapshot, names, mentions)
    pages, foreign = _history_items(snapshot, kb) if kb else ({}, 0)
    settled = set()
    for reason, items in (("mismatch", documents), ("history", pages)):
        for item in items.values():
            entry = reviews.latest.get(item["id"])
            if entry and entry["fingerprint"] == item["fingerprint"]:
                settled.add(item["id"])
                if entry["verdict"] == "wrong":
                    found["disputed"].append(item | {"why": _by(entry)})
            else:
                found[reason].append(item)

    for entry in reviews.latest.values():
        if entry["id"] in settled or entry["id"] in documents or entry["id"] in pages:
            continue
        if entry["id"].startswith("requirement:"):
            continue  # its page now agrees with the code, or was not asked for
        atom = snapshot.atom(entry["id"])
        item = {"id": entry["id"], "path": atom and atom["path"],
                "line": atom and atom["start_line"]}
        if atom is None:
            found["lapsed"].append(item | {"why": f"{_by(entry)}；这个条目已不存在"})
        elif atom["kind"] == DOCUMENT:
            continue  # nothing in the section is at odds with the code now
        elif not verifier.review(atom)[1]:
            found["lapsed"].append(item | {"why": f"{_by(entry)}；之后代码改过"})
        elif entry["verdict"] == "wrong":
            found["disputed"].append(item | {"why": _by(entry)})

    failing: dict[str, list[str]] = {}
    for run in snapshot.runs():
        if {"failed", "error"} & set(run["outcomes"]):
            failing.setdefault(run["test"], []).append(run["target"].partition("::")[2])
    for test in snapshot.failing_tests():
        used = failing.get(test["id"], [])
        found["failing"].append(_item(test, "用到 " + "、".join(used[:3]) + (
            f" 等 {len(used)} 个定义" if len(used) > 3 else "") if used else "没找到它用到的定义"))

    waiting = 0  # tested, but without results
    for atom in snapshot.searchable():  # none of the tests
        if not is_verifiable(atom):
            continue
        commands = [i for i in snapshot.interfaces(atom["id"]) if i["type"] in COMMANDS]
        if commands or mentions.get(atom["id"]):
            status = verifier.status(atom)
            if status.gap == "results":
                waiting += 1
            elif status.state == "unverified":
                count = mentions.get(atom["id"], 0)
                about = [f"文档提到 {count} 处"] if count else []
                about += [f"命令 {commands[0]['name']}"] if commands else []
                found["untested"].append(
                    _item(atom, "；".join([*about, *status.basis])) | {"weight": count})
    found["untested"].sort(key=lambda item: -item["weight"])
    return {"repo": snapshot.info["repo"], "commit": snapshot.info["commit"], "found": found,
            "waiting": waiting, "reports": len(snapshot.reports()), "foreign": foreign,
            "elsewhere": reviews.elsewhere}


def _item(atom: dict, why: str) -> dict:
    return {"id": atom["id"], "path": atom["path"], "line": atom["start_line"], "why": why}


def _by(entry: dict) -> str:
    note = f"：{entry['note']}" if entry["note"] else ""
    return f"{entry['by']} 于 {entry['at'][:10]} 审核{note}"


def reviewable(snapshot: Snapshot, query: str, kb: str | None = None) -> tuple[str, str]:
    """The id a review of ``query`` is kept under, and its fingerprint."""
    if query.startswith("requirement:"):
        if not kb:
            raise SnapshotError("审核历史需求页时，请用 --kb 指明知识库目录。")
        item = _history_items(snapshot, kb)[0].get(query)
        if item is None:
            raise SnapshotError(f"{query} 没有与代码不一致的地方，或不存在，无需审核。")
        return item["id"], item["fingerprint"]
    found = choose(snapshot, query)
    if len(found) != 1:
        raise SnapshotError(f"有 {len(found)} 个条目叫 {query}，请用编号指定一个。" if found
                            else f"没有叫 {query} 的条目。")
    atom = reviewed_atom(snapshot, found[0])
    if atom["kind"] == DOCUMENT:
        item = _document_items(snapshot, _Names(snapshot), {}).get(atom["id"])
        if item is None:
            raise SnapshotError("这一节没有与代码不一致的地方，无需审核。")
        return item["id"], item["fingerprint"]
    if not is_verifiable(atom):
        raise SnapshotError("只能审核函数、类、命令、SQL 表和待核的说明；测试请重新导入结果。")
    return atom["id"], fingerprint(snapshot, atom)


# --- documents --------------------------------------------------------

def _document_items(snapshot: Snapshot, names: "_Names", mentions: dict[str, int]) -> dict:
    """Sections naming what the code lacks, by id; counts in ``mentions``
    how often each definition is named."""
    items: dict[str, dict] = {}
    for path, lines in snapshot.documents(""):
        if any(_CHANGELOG_RE.match(part) for part in path.split("/")):
            continue  # tells of the past
        sections = None
        absent: dict[str, dict[str, int]] = {}
        for number, name in _code_names(lines):
            target, why = names.look_up(name)
            if target:
                mentions[target] = mentions.get(target, 0) + 1
            elif why:
                sections = sections or snapshot.in_file(path)
                section = next((s for s in sections
                                if s["start_line"] <= number <= s["end_line"]), None)
                if section:
                    absent.setdefault(section["id"], {}).setdefault(why, number)
        for section in sections or ():
            if whys := absent.get(section["id"]):
                text = "\n".join(lines[section["start_line"] - 1:section["end_line"]])
                items[section["id"]] = _item(section, "；".join(whys)) | {
                    "line": min(whys.values()), "fingerprint": digest(text, *sorted(whys))}
    return items


def _code_names(lines: list[str]) -> Iterator[tuple[int, str]]:
    """Dotted names standing alone in inline code, with line numbers.
    Code blocks are left out: examples define names of their own."""
    fence = ""
    for number, line in enumerate(lines, 1):
        run = _FENCE_RUN_RE.match(line)
        if run and not fence:
            fence = run[2]
        elif run and run[2].startswith(fence) and not run[3].strip():
            fence = ""
        elif not fence:
            for span in _BACKTICK_RE.findall(line):
                text = span.strip("`").strip()
                if titled := re.search(r"<([^<>]+)>$", text):  # `title <target>`
                    text = titled[1]
                if match := _NAME_RE.fullmatch(text):
                    name, called = match[1], text.endswith(")")
                    # A lone word such as `file` is rarely a function.
                    if called or "." in name or "_" in name.strip("_") or name[0].isupper():
                        yield number, name


class _Names:
    """What the names in documents refer to."""

    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self.tops: dict[str, list[dict]] = {}
        for atom in snapshot.searchable():
            if atom["language"] == "python" and atom["kind"] == IMPLEMENTATION \
                    and "." not in atom["qualname"]:
                self.tops.setdefault(atom["name"], []).append(atom)
        self.packages: dict[str, list[str]] = {}
        paths = {file["path"] for file in snapshot.files("ok")}
        for path in paths:
            package, _, name = path.rpartition("/")
            # Elsewhere the name it is imported by may have more parts.
            if name == "__init__.py" and os.path.dirname(package) in ("", "src", "lib"):
                self.packages.setdefault(package.rpartition("/")[2], []).append(path)
        self.paths = paths
        self._trees: dict[str, ast.Module | None] = {}
        self._attributes: dict[str, set[str] | None] = {}
        self._bound: dict[str, set[str] | None] = {}
        self._known: dict[str, tuple[str | None, str | None]] = {}

    def look_up(self, name: str) -> tuple[str | None, str | None]:
        """The id of the definition meant, or why there is none; both
        None if that is not certain."""
        if name not in self._known:
            self._known[name] = self._look_up(name)
        return self._known[name]

    def _look_up(self, name: str) -> tuple[str | None, str | None]:
        owner, _, last = name.rpartition(".")
        if last in _EXTENSIONS or len(last) < 3:
            return None, None
        atoms = self.tops.get(owner.rpartition(".")[2], []) if owner else self.tops.get(last, [])
        if not owner:
            return (atoms[0]["id"], None) if len(atoms) == 1 else (None, None)
        if len(atoms) == 1 and atoms[0]["type"] == "class":
            for member in self.snapshot.members(atoms[0]):
                if member["qualname"] == f"{atoms[0]['name']}.{last}":
                    return member["id"], None
            known = self.attributes(atoms[0])
            if known is None or last in known or last.startswith("__"):
                return None, None
            return None, f"{atoms[0]['name']} 没有 {last}"
        packages = self.packages.get(owner, [])
        if len(packages) == 1 and "." not in owner:
            tops = self.tops.get(last, [])
            bound = self.bound(packages[0])
            if bound is None or last in bound or last.startswith("__"):
                return (tops[0]["id"], None) if len(tops) == 1 and last in (bound or ()) \
                    else (None, None)
            return None, f"{owner} 没有 {last}"
        return None, None

    def _tree(self, path: str) -> ast.Module | None:
        if path not in self._trees:
            try:
                self._trees[path] = ast.parse("\n".join(self.snapshot.lines(path)))
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                self._trees[path] = None
        return self._trees[path]

    def bound(self, path: str) -> set[str] | None:
        """Names a package has; None if they cannot all be told."""
        if path not in self._bound:
            tree = self._tree(path)
            names = _bound_names(tree) if tree else None
            if names is not None:
                here = os.path.dirname(path) + "/"
                names |= {other[len(here):].partition("/")[0].removesuffix(".py")
                          for other in self.paths if other.startswith(here)}
            self._bound[path] = names
        return self._bound[path]

    def attributes(self, atom: dict) -> set[str] | None:
        """Names an instance of a class has; None if they cannot all be told."""
        if atom["id"] not in self._attributes:
            self._attributes[atom["id"]] = None  # should bases form a circle
            self._attributes[atom["id"]] = self._read_attributes(atom)
        return self._attributes[atom["id"]]

    def _read_attributes(self, atom: dict) -> set[str] | None:
        tree = self._tree(atom["path"])
        node = next((n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
                     and n.name == atom["name"] and n.end_lineno == atom["end_line"]), None) \
            if tree else None
        if node is None or node.keywords:
            return None
        if any("dataclass" not in ast.unparse(decorator) for decorator in node.decorator_list):
            return None
        names = _bound_names(node)
        if names is None:
            return None
        for child in ast.walk(node):
            if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name) \
                    and isinstance(child.ctx, ast.Store):
                names.add(child.attr)  # self.x = ..., whatever self is called
            elif isinstance(child, ast.Name) and child.id in ("setattr", "vars") \
                    or isinstance(child, ast.Attribute) and child.attr == "__dict__":
                return None
        bases = [base.value if isinstance(base, ast.Subscript) else base for base in node.bases]
        bases = [base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", None)
                 for base in bases]
        names |= set(dir(type))  # what any class has
        linked = {link["target"] for link in self.snapshot.uses([atom["id"]], forward=True)
                  if link["via"] == "base" and link["candidates"] == 1}
        parents = {parent["name"]: parent for parent in map(self.snapshot.atom, linked)}
        for base in bases:
            if base in parents:
                inherited = self.attributes(parents[base])
            else:
                kind = _PLAIN_BASES.get(base) or getattr(builtins, base or "", None)
                inherited = {*dir(kind), *dir(type(kind))} if isinstance(kind, type) else None
            if inherited is None:
                return None
            names |= inherited
        return names


def _bound_names(scope: ast.Module | ast.ClassDef) -> set[str] | None:
    """Names bound in a module or class body, also under ``if`` and
    ``try``; None if some are only known at run time."""
    names: set[str] = set()
    waiting: list[ast.AST] = list(scope.body)
    while waiting:
        node = waiting.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in ("__getattr__", "__getattribute__"):
                return None
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(alias.name == "*" for alias in node.names):
                return None
            names |= {alias.asname or alias.name.partition(".")[0] for alias in node.names}
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in ("exec", "globals", "setattr", "vars", "locals"):
            return None
        else:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
            waiting += ast.iter_child_nodes(node)
    if "__slots__" in names:
        names |= {n.value for n in ast.walk(scope)
                  if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    return names


# --- requirement pages ------------------------------------------------

def _history_items(snapshot: Snapshot, kb: str) -> tuple[dict[str, dict], int]:
    """Pages of ``build`` citing files or definitions that are gone;
    and how many pages share no file with this repository."""
    folder = os.path.join(kb, "requirements")
    if not os.path.isdir(folder):
        raise SnapshotError(f"{kb} 里没有 requirements 目录。")
    items, foreign = {}, 0
    for file in sorted(os.listdir(folder)):
        if not file.endswith(".md"):
            continue
        with open(os.path.join(folder, file), encoding="utf-8") as fh:
            text = fh.read()
        cited, absent, first = 0, [], None
        table = text.rpartition("\n## 相关文件 / 函数\n")
        start = table[0].count("\n") + 3  # below the heading
        for number, line in enumerate(table[2].splitlines(), start):
            row = re.match(r"\| \[([^\]]+)\]\([^)]*\) \|", line)
            if not row:
                if line.startswith("## "):
                    break
                continue
            known = snapshot.file(row[1])
            cited += known is not None
            if known is None:
                absent.append(f"{row[1]} 不存在")
            elif known["status"] == "ok":
                here = {a["qualname"] for a in snapshot.in_file(row[1])}
                absent += [f"{row[1]} 没有 {name}" for name in re.findall(
                    r"`([^`]+)` \(L\d+\)", line) if name not in here]
            if absent and first is None:
                first = number
        if not cited:
            foreign += 1
        elif absent:
            item = f"requirement:{file.removesuffix('.md')}"
            why = "；".join(absent[:3]) + (f" 等 {len(absent)} 处" if len(absent) > 3 else "")
            items[item] = {"id": item, "path": f"{folder}/{file}", "line": first, "why": why,
                           "fingerprint": digest(text, *absent)}
    return items, foreign


# --- output -----------------------------------------------------------

def render(result: dict, *, reasons: list[str] | None = None, limit: int = DEFAULT_LIMIT) -> str:
    found = {reason: items for reason, items in result["found"].items()
             if not reasons or reason in reasons}
    total = sum(map(len, found.values()))
    out = [f"快照 {result['repo']}@{result['commit'][:12]}：待核 {total} 项"]
    if not result["reports"]:
        out.append("还没有导入测试结果（reqkb results），所以没有一项能靠测试算作已验证。")
    if result["waiting"]:
        out.append(f"另有 {result['waiting']} 个有说明的定义或命令有测试调用，但没有运行结果，未列入。")
    if result["foreign"]:
        out.append(f"{result['foreign']} 页历史需求与本仓库没有共同文件，未核对。")
    if result["elsewhere"]:
        out.append(f"审核文件里有 {result['elsewhere']} 条属于别的仓库，未使用。")
    for reason, items in found.items():
        if not items:
            continue
        rest = f"，列出 {limit} 项" if len(items) > limit else ""
        out += ["", f"## {REASONS[reason]}（{reason}）：{len(items)} 项{rest}"]
        for item in items[:limit]:
            place = f"  {item['path']}#L{item['line']}" if item["path"] else ""
            out += [f"- {_short(item['why'], 300)}", f"  {item['id']}{place}"]
    if total:
        out += ["", "核对后记录：reqkb review --q <编号> --verdict confirmed|wrong --by <审核人>"]
    return "\n".join(out) + "\n"
