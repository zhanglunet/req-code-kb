"""The facts of one release as JSON Lines, for other systems to take in
(docs/facts.md).

One header, then a fact a line: things with an ``id``, relations
``from`` one ``to`` another, and what could not be told. Two exports of
one commit are the same, byte for byte. No source code is in them.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable

from . import __version__, ontology
from .atoms import IMPLEMENTATION, TEST, SnapshotError, _atom_id
from .chain import MENTION, SURE, reach
from .entries import HTTP
from .requests import ENDPOINT
from .treesitter import MODULE

SCHEMA = "reqkb.facts/1"
# How far a fact can be relied on. What a person or a model wrote into the
# map is told apart from what the code says.
CERTAIN, POSSIBLE, UNKNOWN, UNCONFIRMED = "certain", "possible", "unknown", "unconfirmed"
_HOW = {"read": "reads", "write": "writes", "schema": "alters", MENTION: "mentions"}
_MORE = {"uses": ("calls",), "mentions": ("reads", "writes", "alters")}


def facts(data: dict, system: str, release: str) -> list[dict]:
    """The header and the facts of a trace, in a fixed order."""
    for name, value in (("系统名", system), ("版本号", release)):
        if not value.strip() or not value.isprintable():
            raise SnapshotError(f"{name}不能是空的，也不能换行。")
    found = _Facts(data)
    things = sorted(found.things.values(), key=lambda f: (f["type"], f["id"]))
    relations = sorted(found.relations.values(), key=lambda f: (f["type"], f["from"], f["to"]))
    unknown = sorted(found.unknown, key=lambda f: json.dumps(f, ensure_ascii=False, sort_keys=True))
    rows = [*things, *relations, *unknown]
    return [{
        "type": "header", "schema": SCHEMA, "system": system, "release": release, "repo": data["repo"],
        "commit": data["commit"], "commit_date": data["date"], "generator": f"reqkb {__version__}",
        "languages": sorted(data["languages"]),
        "counts": dict(sorted(Counter(row["type"] for row in rows).items())),
    }, *rows]


def write(rows: Iterable[dict]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows)


class _Facts:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.things: dict[str, dict] = {}
        self.relations: dict[tuple[str, str, str], dict] = {}
        self.unknown: list[dict] = []
        # Definitions by file and name; several may share one.
        self.named: dict[tuple[str, str], list[tuple[int, int, str]]] = defaultdict(list)
        self.in_file: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
        # The key of #12 is "#-12".
        self.names = {r["key"]: "requirement:" + re.sub(r"(?<=\W)-(?=\d+$)", "", r["key"])
                      for r in data["requirements"]}
        self._files()
        self._requirements()
        self._uses()
        if data["chains"]:
            self._chains(data["chains"])
        self._undeclared(data["undeclared"], any(r["kind"] == HTTP for r in (data["chains"] or {"routes": ()})["routes"]))
        if data.get("ontology"):
            self._objects(data["ontology"])
        # Said once: a call of the chains tells more than a use, and what is
        # done with a table more than that it is named.
        for kind, start, end in list(self.relations):
            module = _atom_id(IMPLEMENTATION, start[5:], MODULE, 1) if start.startswith("file:") else start
            if any((more, one, end) in self.relations for more in _MORE.get(kind, ())
                   for one in (start, module)):
                del self.relations[kind, start, end]

    # --- collecting ----------------------------------------------------

    def _thing(self, id_: str, type_: str, at: list[str], basis: str = CERTAIN, /, **more) -> None:
        self.things[id_] = {"type": type_, "id": id_, "at": at, "basis": basis, **more}

    def _relate(self, kind: str, start: str, end: str, at: Iterable[str] = (),
                basis: str = CERTAIN, **more) -> None:
        """One relation for each kind and pair, as sure as the surest."""
        known = self.relations.get((kind, start, end))
        if known is None:
            self.relations[kind, start, end] = {
                "type": kind, "from": start, "to": end, "at": _in_order(at), "basis": basis, **more}
            return
        known["at"] = _in_order([*known["at"], *at])
        if basis == CERTAIN:
            known.update(basis=basis, **more)

    def _not_known(self, reason: str, detail: str, at: Iterable[str] = (), start: str = "") -> None:
        self.unknown.append({"type": "unknown", "reason": reason, **({"from": start} if start else {}),
                             "at": _in_order(at), "basis": UNKNOWN, "detail": detail})

    def _code(self, path: str, name: str, line: int) -> str | None:
        """The definition of that name around a line."""
        return next((id_ for start, end, id_ in self.named.get((path, name), ())
                     if start <= line <= end), None)

    def _around(self, path: str, line: int) -> str:
        """The innermost definition around a line, else the file."""
        found = [(end - start, id_) for start, end, id_ in self.in_file[path] if start <= line <= end]
        return min(found)[1] if found else f"file:{path}"

    # --- files, definitions and requirements ----------------------------

    def _files(self) -> None:
        for path, file in self.data["files"].items():
            if not file["now"]:
                continue
            if file["kind"] != "test":
                self._thing(f"file:{path}", "file", [path], kind=file["kind"],
                            analysed=file["read"], about=file["about"])
                if file["unread"]:
                    self._not_known("file", "没有分析这个代码文件，不知道它的定义和调用", [path], f"file:{path}")
            seen = Counter()
            for definition in file["defs"]:
                kind = TEST if definition["test"] else IMPLEMENTATION
                seen[kind, definition["name"]] += 1
                name = _atom_id(kind, path, definition["name"], seen[kind, definition["name"]])
                if kind == TEST or file["kind"] == "test":
                    continue
                place = (definition["line"], definition["end"], name)
                self.named[path, definition["name"]].append(place)
                self.in_file[path].append(place)
                self._thing(name, "code", [f"{path}:{definition['line']}"], name=definition["name"],
                            path=path, end=definition["end"])
                for key in definition["reqs"]:
                    self._relate("changed", self.names[key], name)

    def _requirements(self) -> None:
        outline = self.data["outline"] or {"capabilities": [], "requirements": {}, "problems": []}
        commits = Counter(c["req"] for c in self.data["commits"])
        for capability in outline["capabilities"]:
            self._thing(f"capability:{capability['id']}", "capability", [], UNCONFIRMED,
                        name=capability["name"], about=capability["about"])
        for requirement in self.data["requirements"]:
            key, planned = requirement["key"], outline["requirements"].get(requirement["key"])
            self._thing(self.names[key], "requirement", [], name=requirement["name"],
                        title=requirement["title"], commits=commits[key], **({"goal": {
                            "text": planned["goal"], "source": planned["source"],
                            "basis": UNCONFIRMED}} if planned else {}))
        for key, planned in outline["requirements"].items():
            self._relate("belongs_to", self.names[key], f"capability:{planned['capability']}",
                         basis=UNCONFIRMED)
            for relation in planned["relations"]:
                self._relate("relates_to", self.names[key], self.names[relation["to"]],
                             [f"{planned['source']}:{relation['line']}"], UNCONFIRMED,
                             why=relation["why"])
        for commit in self.data["commits"]:
            for path in commit["paths"] if commit["req"] else ():
                if f"file:{path}" in self.things:
                    self._relate("changed", self.names[commit["req"]], f"file:{path}")
        for problem in outline["problems"]:
            self._not_known("map", problem)

    def _uses(self) -> None:
        """What code uses outside the chains as well; not the tests."""
        for path, file in self.data["files"].items():
            if file["kind"] == "test":
                continue
            for definition in file["defs"]:
                if not (used := self._code(path, definition["name"], definition["line"])):
                    continue
                for user in definition["users"]:
                    if not user["test"]:
                        start = self._code(user["path"], user["name"], user["line"]) \
                            or f"file:{user['path']}"
                        self._relate("uses", start, used, [f"{user['path']}:{user['line']}"])
                for line in definition["inside"]:
                    if (start := self._around(path, line)) != used:
                        self._relate("uses", start, used, [f"{path}:{line}"])

    # --- chains ---------------------------------------------------------

    def _chains(self, chains: dict) -> None:
        entries = self._entries(chains["routes"])
        at_place = {}
        for route, entry in zip(chains["routes"], entries):
            at_place.setdefault((f"{route['method']} {route['url']}", route["path"], route["line"]), entry)
        unnamed = self._unnamed(chains["steps"])
        steps = [at_place[step["name"], step["path"], step["line"]] if step.get("kind") == ENDPOINT
                 else self._code(step["path"], step["name"], step["end"]) or unnamed[number]
                 for number, step in enumerate(chains["steps"])]
        for name, table in chains["tables"].items():
            self._thing(f"table:{name}", "table",
                        [f"{table['path']}:{table['line']}"] if table["path"] else [],
                        name=name, model=table["model"], named_by_rule=table["derived"])
            for entry in table.get("requirements", ()):
                if entry["changed"]:
                    self._relate("changed", self.names[entry["key"]], f"table:{name}",
                                 basis=_basis(entry["sure"]))
        for step, start in zip(chains["steps"], steps):
            if step.get("kind") == ENDPOINT:
                continue  # its calls are those of the entry
            for call in step["calls"]:
                lines = [line for line, _ in call.get("sites", ())] or [call["line"]]
                self._relate("calls", start, steps[call["to"]], [f"{step['path']}:{n}" for n in lines],
                             _basis(call["way"] in SURE), way=call["way"])
            for access in step["tables"]:
                self._access(start, step, access, True)
            for entry in step["unknown"]:
                if not entry["common"]:  # those are most likely of Python's own types
                    self._not_known("call", entry["what"], [f"{step['path']}:{entry['line']}"], start)
            for entry in step.get("unmatched", ()):
                self._not_known("request", f"{entry['method']} {entry['url']}：{entry['why']}",
                                [f"{step['path']}:{entry['line']}"], start)
        for route, entry in zip(chains["routes"], entries):
            place = [f"{route['path']}:{route['line']}"]
            handler = None if route["handler"] is None else steps[route["handler"]]
            if handler is not None:
                self._relate("runs", entry, handler, place, way="handler")
            for around in route["around"]:
                # A Next.js function that asks for the method itself is its own start.
                self._relate("runs", entry, steps[around["to"]], [f"{around['path']}:{around['line']}"],
                             way="handler" if steps[around["to"]] == handler else around["way"])
            for what in route["unknown"]:
                self._not_known("entry", what, place, entry)
            for at, way in reach(chains, route).items():
                for access in chains["steps"][at]["tables"]:
                    self._access(entry, chains["steps"][at], access, way.runs(access))
            for changed in route.get("requirements", ()):
                if changed["changed"]:
                    self._relate("changed", self.names[changed["key"]], entry,
                                 basis=_basis(changed["sure"]))

    def _undeclared(self, places: dict, found: bool) -> None:
        """Where more may start; ``found`` tells whether there is any endpoint."""
        for path, line in places["unclear"]:
            self._not_known("declaration", "这处声明看不懂，没有收录", [f"{path}:{line}"])
        for one in places["unsupported"]:
            self._not_known("framework", f"用到了 {one['name']}，还不支持，它的接口没有收录",
                            [f"{one['path']}:{one['line']}"])
        if not found and not places["unclear"] and not places["unsupported"]:
            for name in places["frameworks"]:
                self._not_known("framework", f"用到了 {name}，但没有找到接口")
        for path in places["unread"]:
            self._not_known("file", "读不了这个文件", [path])
        for language in places["not_enabled"]:
            self._not_known("language", f"没有启用 {language}，它的文件没有分析")

    def _objects(self, known: dict) -> None:
        """What people call the tables, where that is to be told."""
        for one in known["objects"]:
            id_ = ontology.spelled(one)
            self._thing(id_, "object", [], UNCONFIRMED, name=one["name"], label=one["label"],
                        aliases=one["aliases"], namespace=known["namespace"])
            if one["table"]:
                self._relate("stored_in", id_, f"table:{one['table']}", basis=UNCONFIRMED)
            else:
                self._not_known("object", one["problem"], start=id_)
        for problem in known["problems"]:
            self._not_known("object", problem)

    def _entries(self, routes: list[dict]) -> list[str]:
        """An id for each: its address, and where that is not the only
        one, its place. The line is no part of it: that changes often."""
        # Only endpoints have a method; the others a word for people there.
        names = [f"endpoint:{r['method']} {r['url']}" if r["kind"] == HTTP else f"{r['kind']}:{r['url']}"
                 for r in routes]
        shared = Counter(names)
        names = [f"{name}@{r['path']}" if shared[name] > 1 else name for name, r in zip(names, routes)]
        seen = Counter()
        for number, (name, route) in enumerate(zip(names, routes)):
            seen[name] += 1
            if seen[name] > 1:
                names[number] = f"{name}@{seen[name]}"
            self._thing(names[number], "entry", [f"{route['path']}:{route['line']}"],
                        kind=route["kind"], name=route["url"], framework=route["framework"],
                        **({"method": route["method"]} if route["kind"] == HTTP else {}),
                        **({"trigger": route["trigger"]} if route["trigger"] else {}))
        return names

    def _unnamed(self, steps: list[dict]) -> dict[int, str]:
        """Ids of steps that are no definition: the code of a script
        outside functions, which the index knows by a name of its own,
        and functions without a name, numbered as they stand in the file."""
        found, seen = {}, Counter()
        for number, step in sorted(enumerate(steps), key=lambda s: (s[1]["path"], s[1]["line"], s[1]["end"])):
            path, name = step["path"], step["name"]
            if step.get("kind") == ENDPOINT or self._code(path, name, step["end"]):
                continue
            whole = name == path.rpartition("/")[2] and self.data["files"].get(path, {}).get("script")
            kind, name = (IMPLEMENTATION, MODULE) if whole else ("unnamed", name)
            seen[path, name] += 1
            found[number] = _atom_id(kind, path, name, seen[path, name])
            self._thing(found[number], "code", [f"{path}:{step['line']}"], name=name, path=path,
                        end=step["end"])
            for key in step.get("reqs", ()):
                self._relate("changed", self.names[key], found[number])
        return found

    def _access(self, start: str, step: dict, access: dict, sure: bool) -> None:
        """A model only mentioned may be read, written or neither."""
        self._relate(_HOW[access["how"]], start, f"table:{access['table']}",
                     [f"{step['path']}:{n}" for n in access.get("lines", [access["line"]])],
                     _basis(sure and access["how"] != MENTION))


def _basis(sure: bool) -> str:
    return CERTAIN if sure else POSSIBLE


def _in_order(places: Iterable[str]) -> list[str]:
    def key(place: str) -> tuple[str, int]:
        path, _, line = place.rpartition(":")
        return (path, int(line)) if path and line.isdigit() else (place, 0)

    return sorted(set(places), key=key)
