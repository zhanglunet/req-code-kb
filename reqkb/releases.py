"""Questions to stored releases (docs/mcp.md).

A store is a folder of files made by ``reqkb export``. Everything here
is answered from those files alone: no repository, no source code, and
nothing that has not been released. An answer names its release, how
sure each part is, and what could not be told.
"""

from __future__ import annotations

import json
import math
import threading
from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import Iterable
from pathlib import Path

from . import chain, missed, ontology
from .atoms import SnapshotError
from .facts import CERTAIN, POSSIBLE, SCHEMA
from .retrieve import tokenize

DEFAULT_LIMIT, MAX_LIMIT = 30, 200
_MOST_ASKED = 500  # characters of a question
_KEPT = 4  # releases held in memory
TYPES = ("entry", "code", "table", "requirement", "capability", "file", "object")
_TABLE = ("reads", "writes", "alters", "mentions")
_STEPS = ("runs", "calls")
_NAMES = {"name": 3.0, "label": 3.0, "title": 3.0, "model": 3.0, "about": 1.0, "path": 1.0}
_SHOWN = ("system", "release", "commit", "commit_date")


class Store:
    """The releases in a folder, looked at anew for every question, so
    that a file added or replaced counts at once."""

    def __init__(self, folder: str) -> None:
        self.folder = Path(folder)
        if not self.folder.is_dir():
            raise SnapshotError(f"找不到存放发布包的目录 {folder}。")
        self._heads: dict[tuple, dict | str] = {}
        self._open: OrderedDict[tuple, Release] = OrderedDict()
        self._lock = threading.Lock()

    def _scan(self) -> tuple[dict[tuple[str, str], list[tuple[tuple, dict]]], list[dict]]:
        """Headers by system and release, and the files that are none."""
        found, problems, heads = defaultdict(list), [], {}
        for path in sorted(self.folder.rglob("*.jsonl")):
            try:
                stat = path.stat()
                key = (path, stat.st_mtime_ns, stat.st_size)
                heads[key] = head = self._heads.get(key) or _head(path)
            except OSError as exc:
                head = f"读不了：{exc.strerror}"
            if isinstance(head, str):
                problems.append({"file": self._name(path), "why": head})
            else:
                found[head["system"], head["release"]].append((key, head))
        self._heads = heads
        return found, problems

    def _name(self, path: Path) -> str:
        return path.relative_to(self.folder).as_posix()

    def releases(self, system: str = "") -> dict:
        """What can be asked about, the latest of each system first."""
        with self._lock:
            found, problems = self._scan()
        listed = []
        for files in found.values():
            head = files[0][1]
            if system in ("", head["system"]):
                listed.append({k: head[k] for k in (*_SHOWN, "repo", "languages", "counts")}
                              | {"latest": [head["release"]] == _latest(found, head["system"])})
            if len(files) > 1:
                problems.append({"file": "、".join(self._name(key[0]) for key, _ in files),
                                 "why": "系统名和版本号相同，查这个版本会报错，请只留一个"})
        listed.sort(key=lambda r: (r["commit_date"], r["release"]), reverse=True)
        listed.sort(key=lambda r: r["system"])
        return {"releases": listed, "problems": problems}

    def open(self, system: str = "", release: str = "") -> "Release":
        """One release. Without a name it is the latest, by the date of
        its commit; where that does not tell, it has to be named."""
        with self._lock:
            found, _ = self._scan()
            systems = sorted({name for name, _ in found})
            if not systems:
                raise SnapshotError("目录里还没有发布包，先用 reqkb export 导出一个。")
            if not system and len(systems) > 1:
                raise SnapshotError(f"有几个系统，请用 system 指明：{'、'.join(systems)}。")
            system = system or systems[0]
            if system not in systems:
                raise SnapshotError(f"没有系统 {system} 的发布包，现有：{'、'.join(systems)}。")
            latest = _latest(found, system)
            known = sorted(r for s, r in found if s == system)
            if not release and len(latest) > 1:
                raise SnapshotError(
                    f"{system} 有几个版本的提交日期相同，分不出哪个最新，请用 release 指明：{'、'.join(latest)}。")
            release = release or latest[0]
            if release not in known:
                raise SnapshotError(f"{system} 没有版本 {release} 的发布包，现有：{'、'.join(known)}。")
            files = found[system, release]
            if len(files) > 1:
                raise SnapshotError(f"{system} {release} 有几个发布包，不知道用哪个："
                                    f"{'、'.join(self._name(key[0]) for key, _ in files)}。")
            key = files[0][0]
            if key not in self._open:
                self._open[key] = Release(_rows(key[0]), latest == [release])
            self._open.move_to_end(key)
            while len(self._open) > _KEPT:
                self._open.popitem(last=False)
            answering = self._open[key]
            answering.head["latest"] = latest == [release]
            return answering


def _latest(found: Iterable[tuple[str, str]], system: str) -> list[str]:
    """The releases with the latest commit, more than one on a tie."""
    dates = {release: files[0][1]["commit_date"]
             for (name, release), files in found.items() if name == system}
    return sorted(r for r, date in dates.items() if date == max(dates.values()))


def _head(path: Path) -> dict | str:
    """The header, or why the file has none that can be used."""
    try:
        with open(path, encoding="utf-8") as fh:
            head = json.loads(fh.readline(1 << 20))
    except ValueError:
        return "第一行不是发布包的文件头"
    if not isinstance(head, dict) or head.get("type") != "header":
        return "第一行不是发布包的文件头"
    if head.get("schema") != SCHEMA:
        return f"格式是 {head.get('schema')}，这里只认 {SCHEMA}"
    if not all(isinstance(head.get(k), str) for k in (*_SHOWN, "repo")) \
            or not isinstance(head.get("counts"), dict) or not isinstance(head.get("languages"), list):
        return "文件头缺少内容"
    return head


def _rows(path: Path) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh]
        whole = Counter(row["type"] for row in rows[1:]) == Counter(rows[0]["counts"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SnapshotError(f"读不了发布包 {path.name}：{exc}") from exc
    if not whole:
        raise SnapshotError(f"发布包 {path.name} 不完整：行数和文件头里写的对不上，请重新导出。")
    return rows


class Release:
    def __init__(self, rows: list[dict], latest: bool = True) -> None:
        self.head = {k: rows[0][k] for k in _SHOWN} | {"latest": latest}
        self.things = {row["id"]: row for row in rows if "id" in row}
        self.out: dict[str, list[dict]] = defaultdict(list)
        self.into: dict[str, list[dict]] = defaultdict(list)
        self.unknown: dict[str, list[dict]] = defaultdict(list)
        self.in_file: dict[str, list[str]] = defaultdict(list)
        for row in rows[1:]:
            if row["type"] == "unknown":
                self.unknown[row.get("from", "")].append(row)
            elif "to" in row:
                self.out[row["from"]].append(row)
                self.into[row["to"]].append(row)
            elif row["type"] == "code":
                self.in_file[row["path"]].append(row["id"])
        # As ``ontology`` asks for them; the names of one project share a namespace.
        objects = [t | {"type": t["id"].partition(":")[2]} for t in self.things.values() if t["type"] == "object"]
        self.objects = {"namespace": objects[0]["namespace"], "objects": objects} if objects else None
        self.not_told = dict(sorted(Counter(
            row["reason"] for found in self.unknown.values() for row in found).items()))
        # Said with every answer: what is missing here looks like nothing is affected.
        self.incomplete = missed.of_release(self.unknown[""])
        self._words: dict[str, dict[str, float]] | None = None

    def _answer(self, kind: str, /, **more) -> dict:
        """``not_told`` counts what is unclear in the whole release."""
        return {**self.head, "kind": kind, **more, "not_told": self.not_told,
                **({"incomplete": self.incomplete} if self.incomplete else {})}

    # --- which thing is meant -------------------------------------------

    def _meant(self, what: str) -> list[str]:
        """The things a question names: by id, else by their exact name,
        else by a part of it."""
        what = _asked(what).removeprefix("./")
        if what in self.things:
            return [what]
        # A business name goes before the code, as in ``reqkb impact``.
        if own := ontology.named(self.objects, what, own=True):
            same = [t["id"] for t in self.things.values() if t["id"] == f"file:{what}" or (
                t["type"] in ("requirement", "capability") and t["name"].casefold() == what.casefold())]
            return sorted([*(o["id"] for o in own), *same])
        found = self._in_code(what)
        # Decision may be a class as well: then it is not clear. Its own table is no other thing.
        objects = [o["id"] for o in ontology.named(self.objects, what)]
        if len(objects) == 1 and set(found) <= {r["to"] for r in self._stored(objects[0])}:
            return objects
        return sorted({*found, *objects})

    def _in_code(self, what: str) -> list[str]:
        path, _, name = what.rpartition(":")
        exact, near = [], []
        for id_, thing in self.things.items():
            kind = thing["type"]
            if kind == "code":
                own = thing["name"]
                if name in (own, own.rpartition(".")[2]) and ("/" + thing["path"]).endswith(
                        "/" + path if path else ""):
                    (exact if name == own else near).append(id_)
            elif kind == "file":
                if id_ == f"file:{what}":
                    exact.append(id_)
                elif id_.endswith("/" + what):
                    near.append(id_)
            elif kind == "entry":
                if what in (thing["name"], f"{thing.get('method')} {thing['name']}"):
                    exact.append(id_)
            elif kind != "object" and what.casefold() == thing["name"].casefold():
                exact.append(id_)
        return sorted(exact) or sorted({*near, *self._like(what)})

    def _like(self, what: str) -> list[str]:
        """As ``reqkb chain`` takes it: /posts/3 for /posts/<id>, a table
        by its model or without its schema, a command by its last word."""
        entries = [t for t in self.things.values() if t["type"] == "entry"]
        found = chain.look_up({
            "routes": [{"id": t["id"], "kind": t["kind"], "url": t["name"],
                        "method": t.get("method", "")} for t in entries],
            "tables": {t["name"]: t for t in self.things.values() if t["type"] == "table"},
            "steps": []}, what)
        return [r["id"] for r in found.get("routes", ())] \
            + [f"table:{name}" for name in found.get("tables", ())]

    def _one(self, what: str, limit: int) -> tuple[dict | None, dict | None]:
        """The thing meant, or the answer that says why it is not clear."""
        ids = self._meant(what)
        if len(ids) == 1:
            return self.things[ids[0]], None
        if not ids:
            return None, self._answer("none", asked=what, note=(
                "这个版本的发布包里没有它。不等于系统里没有：可能名字不同，也可能没有分析到，看 not_told。"
                "可以先用 find 按词查找。"))
        return None, self._answer("unclear", asked=what, note="有多个符合，请换成其中一个 id 再问。",
                                  candidates=_some([self.things[i] for i in ids], limit))

    # --- what people call a table ---------------------------------------

    def _stored(self, id_: str) -> list[dict]:
        return [r for r in self.out.get(id_, ()) if r["type"] == "stored_in"]

    def _called(self, table: str) -> dict:
        """The business objects in a table, in a release that tells them."""
        return {} if not self.objects else {"objects": [
            {k: self.things[r["from"]][k] for k in ("id", "name", "label")}
            for r in self.into.get(table, ()) if r["type"] == "stored_in"]}

    def _of_object(self, thing: dict, limit: int, **more: list) -> dict:
        """A business object is asked about by its table."""
        tables = [self.things[r["to"]] for r in self._stored(thing["id"])]
        used = [t["id"] for t in tables]
        return self._answer(
            "object", thing=thing, table=tables[0] if tables else None,
            entries=_some(self._entries(set(), used), limit),
            code=_some([user for table in used for user in self._users(table)], limit),
            **{name: _some(items, limit) for name, items in more.items()},
            unknown=self._not_clear([thing["id"]], limit),
            note="它存在哪张表是人写的说明，要请人确认；谁在用这张表来自源码。" if tables else
                 "没有对上表，原因见 unknown。只说明没有查到，不等于没有影响，要用文本搜索确认。")

    # --- the way through the code ---------------------------------------

    def _spread(self, starts: Iterable[str], back: bool = False) -> dict[str, tuple[bool, dict | None]]:
        """Everything run from there, or with ``back`` everything that
        runs it: whether some way is certain, and the relation leading to it."""
        found: dict[str, tuple[bool, dict | None]] = {start: (True, None) for start in starts}
        relations, end = (self.into, "from") if back else (self.out, "to")
        for sure in (True, False):  # along the certain ways first
            waiting = deque(found)
            while waiting:
                for row in relations.get(waiting.popleft(), ()):
                    if row["type"] in _STEPS and row[end] not in found \
                            and (row["basis"] == CERTAIN or not sure):
                        found[row[end]] = sure, row
                        waiting.append(row[end])
        return found

    def _tables(self, id_: str) -> list[dict]:
        """What an entry or function does with tables, one for each."""
        found: dict[str, list[dict]] = defaultdict(list)
        for row in self.out.get(id_, ()):
            if row["type"] in _TABLE:
                found[row["to"]].append(row)
        return [{"id": table, **self._called(table), "how": [{k: r[k] for k in ("type", "basis", "at")} for r in rows]}
                for table, rows in sorted(found.items())]

    def _entries(self, ids: set[str], tables: Iterable[str] = (), own: Iterable[str] = ()) -> list[dict]:
        """The entries that may run any of these or use the tables."""
        found = {i: sure for i, (sure, _) in self._spread(ids, back=True).items()
                 if self.things[i]["type"] == "entry"}
        for table in tables:
            for row in self.into.get(table, ()):
                if row["type"] in _TABLE and self.things[row["from"]]["type"] == "entry":
                    found[row["from"]] = found.get(row["from"], False) or row["basis"] == CERTAIN
        found.update(dict.fromkeys(own, True))
        return [{"id": i, "at": self.things[i]["at"], "basis": _basis(sure)}
                for i, sure in sorted(found.items(), key=lambda f: (not f[1], f[0]))]

    def _not_clear(self, ids: Iterable[str], limit: int) -> dict:
        return _some([row for i in ids for row in self.unknown.get(i, ())], limit)

    # --- questions ------------------------------------------------------

    def find(self, words: str, type_: str = "", limit: int = DEFAULT_LIMIT) -> dict:
        """Things whose names, titles and descriptions have the words."""
        _check(limit)
        if type_ and type_ not in TYPES:
            raise SnapshotError(f"type 只能是 {'、'.join(TYPES)}。")
        asked = list(dict.fromkeys(tokenize(_asked(words))))
        if not asked:
            raise SnapshotError("问题里没有可以用来查找的词。")
        if self._words is None:
            self._words = self._index()
        scores: Counter = Counter()
        matched = defaultdict(list)
        absent = []
        for word in asked:
            having = self._words.get(word, {})
            if not having:
                absent.append(word)
            for id_, weight in having.items():
                scores[id_] += weight * math.log(1 + len(self.things) / len(having))
                matched[id_].append(word)
        ranked = sorted((i for i in scores if type_ in ("", self.things[i]["type"])),
                        key=lambda i: (-len(matched[i]), -scores[i], i))
        return self._answer(
            "found", asked=words, words=[w.removeprefix("zh_") for w in asked],
            absent=[w.removeprefix("zh_") for w in absent],
            found=_some([self.things[i] | {"matched": [w.removeprefix("zh_") for w in matched[i]]}
                         for i in ranked], limit),
            note="只比较用词，不懂意思，也不翻译。没找到时换成代码、需求标题或图谱里会出现的说法。")

    def _index(self) -> dict[str, dict[str, float]]:
        index: dict[str, dict[str, float]] = defaultdict(dict)
        for id_, thing in self.things.items():
            texts = [(thing.get(field), weight) for field, weight in _NAMES.items()]
            texts += [(alias, 3.0) for alias in thing.get("aliases", ())]
            texts.append((thing.get("goal", {}).get("text"), 1.0))
            if thing["type"] == "file":
                texts.append((id_[5:], 3.0))
            for text, weight in texts:
                for word in set(tokenize(text or "")):
                    index[word][id_] = max(weight, index[word].get(id_, 0.0))
        return dict(index)

    def chain(self, what: str, limit: int = DEFAULT_LIMIT) -> dict:
        """From an entry or function down to the tables, and from a
        function or table up to the entries."""
        _check(limit)
        thing, unclear = self._one(what, limit)
        if unclear:
            return unclear
        id_, kind = thing["id"], thing["type"]
        if kind == "object":
            return self._of_object(thing, limit)
        if kind not in ("entry", "code", "table"):
            raise SnapshotError("chain 只能查起点、函数、表和业务对象。文件、需求和业务能力请用 impact。")
        above = {"entries": _some([e for e in self._entries(
            {id_} if kind != "table" else set(), [id_] if kind == "table" else ()) if e["id"] != id_], limit)}
        if kind == "table":
            return self._answer(kind, thing=thing, **self._called(id_), **above, code=_some(self._users(id_), limit))
        steps = self._spread([id_])
        tables = self._tables(id_) if kind == "entry" else self._tables_below(steps)
        return self._answer(
            kind, thing=thing, **above, tables=_some(tables, limit),
            steps=_some([{"id": i, "from": row["from"], "way": row.get("way", ""), "at": row["at"],
                          "basis": _basis(sure)} for i, (sure, row) in steps.items() if row], limit),
            unknown=self._not_clear(steps, limit))

    def _tables_below(self, steps: dict[str, tuple[bool, dict | None]]) -> list[dict]:
        """The tables a function comes to, itself or through others."""
        found: dict[tuple[str, str], dict] = {}
        for i, (sure, _) in steps.items():
            for row in self.out.get(i, ()):
                if row["type"] in _TABLE and self.things[i]["type"] == "code":
                    use = found.setdefault((row["to"], row["type"]),
                                           {"type": row["type"], "basis": POSSIBLE, "at": []})
                    use["at"] += [at for at in row["at"] if at not in use["at"]]
                    if sure and row["basis"] == CERTAIN:
                        use["basis"] = CERTAIN
        tables: dict[str, list[dict]] = defaultdict(list)
        for (table, _), use in sorted(found.items()):
            tables[table].append(use)
        return [{"id": table, **self._called(table), "how": how} for table, how in tables.items()]

    def _users(self, table: str) -> list[dict]:
        return [{"id": r["from"], "type": r["type"], "basis": r["basis"], "at": r["at"]}
                for r in self.into.get(table, ())
                if r["type"] in _TABLE and self.things[r["from"]]["type"] == "code"]

    def impact(self, what: str, limit: int = DEFAULT_LIMIT) -> dict:
        """What a change there may touch, and the requirements it was
        written for. For a requirement: what it changed."""
        _check(limit)
        thing, unclear = self._one(what, limit)
        if unclear:
            return unclear
        id_, kind = thing["id"], thing["type"]
        if kind == "capability":
            return self._answer(kind, thing=thing, requirements=_some(
                self._ends(self.into.get(id_, ()), "from", "belongs_to"), limit))
        if kind == "requirement":
            return self._of_requirement(thing, limit)
        if kind == "object":
            return self._of_object(thing, limit, requirements=self._wrote(
                [r["to"] for r in self._stored(id_)]))
        if kind == "table":
            return self._answer(kind, thing=thing, **self._called(id_), entries=_some(self._entries(set(), [id_]), limit),
                                code=_some(self._users(id_), limit),
                                requirements=_some(self._wrote([id_]), limit))
        if kind == "entry":
            return self._answer(
                kind, thing=thing, requirements=_some(self._wrote([id_]), limit),
                used_by=_some(self._used([id_]), limit), tables=_some(self._tables(id_), limit),
                entries=_some([e for e in self._entries({id_}) if e["id"] != id_], limit),
                unknown=self._not_clear([id_], limit))
        path = thing["path"] if kind == "code" else id_[5:]
        parts = [i for i in self.in_file.get(path, ()) if kind == "file" or i == id_
                 or self.things[i]["name"].startswith(thing["name"] + ".")]
        spans = [(_line(self.things[i]), self.things[i]["end"]) for i in parts]
        here = [t for t in self.things.values() if t["type"] in ("table", "entry")
                and t["at"] and t["at"][0].rpartition(":")[0] == path]
        models = [t["id"] for t in here if t["type"] == "table" and (
            kind == "file" or any(start <= _line(t) <= end for start, end in spans))]
        declared = [t["id"] for t in here if t["type"] == "entry" and kind == "file"]
        file = self.things.get(f"file:{path}", {})
        return self._answer(
            kind, thing=thing, analysed=file.get("analysed", False),
            requirements=_some(self._wrote([id_] if kind == "file" else parts), limit),
            used_by=_some(self._used([*parts, f"file:{path}"] if kind == "file" else parts), limit),
            entries=_some(self._entries(set(parts), models, declared), limit), tables=_some(models, limit),
            unknown=self._not_clear([*parts, *([id_] if kind == "file" else [])], limit),
            note="used_by 只列源码里看得出的使用，按名字动态调用的看不出来。entries 只顺着函数调用推，"
                 "常量和类型被谁走到看 used_by。"
                 + ("" if file.get("analysed") else "这个文件没有分析过调用关系，列表为空不说明没人用。"))

    def _of_requirement(self, thing: dict, limit: int) -> dict:
        id_ = thing["id"]
        changed: dict[str, list[dict]] = defaultdict(list)
        for row in self.out.get(id_, ()):
            if row["type"] == "changed":
                changed[self.things[row["to"]]["type"]].append({"id": row["to"], "basis": row["basis"]})
        code = [c["id"] for c in changed["code"]]
        direct = {e["id"] for e in changed["entry"]}
        files = [f | {"analysed": self.things[f["id"]]["analysed"]} for f in changed["file"]]
        return self._answer(
            "requirement", thing=thing,
            capability=self._ends(self.out.get(id_, ()), "to", "belongs_to"),
            related=_some([{k: r[k] for k in ("from", "to", "why", "at", "basis")}
                           for r in (*self.out.get(id_, ()), *self.into.get(id_, ()))
                           if r["type"] == "relates_to"], limit),
            files=_some(files, limit), code=_some(changed["code"], limit),
            entries=_some(changed["entry"], limit), tables=_some(changed["table"], limit),
            passed=_some([e for e in self._entries(set(code)) if e["id"] not in direct], limit),
            used_by=_some(self._used(code), limit),
            note="entries 和 tables 是它改过的；passed 是它没改过、但会走到它写的函数的起点。")

    def _wrote(self, ids: Iterable[str]) -> list[dict]:
        found: dict[str, bool] = {}
        for id_ in ids:
            for row in self.into.get(id_, ()):
                if row["type"] == "changed":
                    found[row["from"]] = found.get(row["from"], False) or row["basis"] == CERTAIN
        return [self.things[i] | {"basis": _basis(sure)} for i, sure in sorted(found.items())]

    def _used(self, ids: list[str]) -> list[dict]:
        """Who uses or calls them, from outside."""
        own = set(ids)
        return [{k: r[k] for k in ("from", "to", "type", "basis", "at")} for i in ids
                for r in self.into.get(i, ()) if r["type"] in ("uses", "calls") and r["from"] not in own]

    def _ends(self, rows: Iterable[dict], end: str, type_: str) -> list[dict]:
        return [self.things[r[end]] for r in rows if r["type"] == type_]

    def evidence(self, what: str, limit: int = DEFAULT_LIMIT) -> dict:
        """All that is recorded about one thing, each with its places."""
        _check(limit)
        thing, unclear = self._one(what, limit)
        if unclear:
            return unclear
        id_ = thing["id"]

        def by_type(rows: Iterable[dict], other: str) -> dict:
            found = defaultdict(list)
            for row in rows:
                found[row["type"]].append({"id": row[other], **{
                    k: v for k, v in row.items() if k not in ("type", "from", "to")}})
            return {type_: _some(entries, limit) for type_, entries in sorted(found.items())}

        return self._answer(thing["type"], thing=thing, to=by_type(self.out.get(id_, ()), "to"),
                            by=by_type(self.into.get(id_, ()), "from"),
                            unknown=self._not_clear([id_], limit))


def _basis(sure: bool) -> str:
    return CERTAIN if sure else POSSIBLE


def _line(thing: dict) -> int:
    return int(thing["at"][0].rpartition(":")[2])


def _some(items: list, limit: int) -> dict:
    """A list cut to size, saying how long it is."""
    return {"total": len(items), "items": items[:limit]}


def _asked(what: str) -> str:
    what = what.strip()
    if not what or len(what) > _MOST_ASKED:
        raise SnapshotError(f"要写明查什么，最多 {_MOST_ASKED} 个字符。")
    return what


def _check(limit: int) -> None:
    if not 1 <= limit <= MAX_LIMIT:
        raise SnapshotError(f"limit 只能是 1 到 {MAX_LIMIT}。")
