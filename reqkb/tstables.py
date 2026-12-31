"""Texts, SQL and database tables in JavaScript and TypeScript.

Knows SQL written out, and the models and queries of Prisma, Drizzle,
TypeORM, Mongoose, Knex, Kysely and Supabase. What only shows when the
program runs comes back as ``HOLE``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import product

from .chain import Table, _snake
from .interfaces import DYNAMIC
from .sqltables import HOLE, READ, WRITE, looks_like_sql
from .tsproject import TsProject, Value

_MOST = 8  # different texts one expression may have
_SAME_TEXT = {"trim", "trimStart", "trimEnd", "toString", "replace", "replaceAll", "concat",
              "normalize", "toUpperCase", "toLowerCase"}
_LOGS = {"log", "warn", "error", "info", "debug", "trace", "fatal", "Error", "describe", "it", "test"}
_DRIZZLE = {"pgTable", "sqliteTable", "mysqlTable", "singlestoreTable", "gelTable", "table"}
_PRISMA_READS = {"findUnique", "findUniqueOrThrow", "findFirst", "findFirstOrThrow", "findMany",
                 "count", "aggregate", "groupBy", "findRaw", "aggregateRaw"}
_PRISMA_WRITES = {"create", "createMany", "createManyAndReturn", "update", "updateMany",
                  "updateManyAndReturn", "upsert", "delete", "deleteMany"}
_NESTED_WRITES = {"create", "createMany", "connectOrCreate", "update", "updateMany", "upsert",
                  "delete", "deleteMany"}
_ORM_WRITES = {"save", "insert", "update", "delete", "remove", "softDelete", "softRemove", "recover",
               "restore", "upsert", "increment", "decrement", "clear", "persist", "nativeInsert",
               "nativeUpdate", "nativeDelete", "persistAndFlush", "removeAndFlush"}
_ORM_READS = {"find", "findOne", "findBy", "findOneBy", "findOneOrFail", "findOneByOrFail",
              "findAndCount", "findAndCountBy", "findByIds", "findOneById", "count", "countBy", "exist",
              "exists", "existsBy", "sum", "average", "minimum", "maximum", "createQueryBuilder",
              "findAll", "preload"}
_MONGOOSE_WRITES = {"create", "insertMany", "updateOne", "updateMany", "deleteOne", "deleteMany",
                    "findOneAndUpdate", "findOneAndDelete", "findOneAndReplace", "findByIdAndUpdate",
                    "findByIdAndDelete", "findByIdAndRemove", "replaceOne", "bulkWrite", "remove"}
_MONGOOSE_READS = {"find", "findOne", "findById", "countDocuments", "estimatedDocumentCount",
                   "exists", "aggregate", "distinct", "count"}
_BUILT_WRITES = {"insert", "update", "delete", "del", "upsert", "increment", "decrement", "truncate",
                 "batchInsert"}
_KYSELY = {"selectFrom": READ, "insertInto": WRITE, "updateTable": WRITE, "deleteFrom": WRITE,
           "replaceInto": WRITE, "mergeInto": WRITE}
_JOINS = {"join", "innerJoin", "leftJoin", "rightJoin", "fullJoin", "crossJoin", "outerJoin",
          "leftOuterJoin", "rightOuterJoin", "fullOuterJoin"}
_NAMED_SQL = re.compile(r"(?<!table\s)(?<!view\s)\b(\w+)\s+as\s+(?:(?:not\s+)?materialized\s*)?"
                        rf"\(\s*(?:select\b|with\b|{re.escape(HOLE)})", re.I)


class Tables:
    def __init__(self, project: TsProject, settings: dict[str, str]) -> None:
        self.project = project
        self.known: dict[str, Table] = {}  # by name
        self.made: dict[tuple[str, int], str] = {}  # the call making one -> its name
        self.called: dict[str, str] = {}  # what Drizzle knows one by -> its name
        self.classes: dict[tuple[str, int], str] = {}
        # Of Prisma: accessor -> model; model -> its fields that are models
        self.models: dict[str, str] = {}
        self.related: dict[str, dict[str, str]] = {}
        self.mapped: dict[str, str] = {}
        self._around: dict[str, dict[int, int]] = {}
        self._read: dict[tuple[str, int, bool], list[str]] = {}
        for path, text in settings.items():
            if path.endswith(".prisma"):
                self._prisma_schema(path, text)
        for path, module in project.modules.items():
            for number, made in enumerate(module.definitions):
                if made["type"] == "constant" and "value" in made:
                    self._made(path, made)
                elif made["type"] == "class":
                    self._entity(path, number, made)
        self._named, written = self._named_queries()
        self._named = {path: names - written for path, names in self._named.items()}

    # --- what declares a table

    def _named_queries(self) -> tuple[dict[str, set[str]], set[str]]:
        """What SQL's WITH and Kysely's ``.with('recent', (db) => ...)`` name in each file:
        a part of the query, read like a table but none. One with the name of
        a table that is written somewhere stays a table, since a page that
        leaves a table out misleads more."""
        named: dict[str, set[str]] = {}
        written: set[str] = set()
        for path, module in self.project.modules.items():
            for node in module.nodes:
                if node[0] in ("s", "t"):
                    # with recent as (select ...), often put together from several texts
                    text = node[1] if node[0] == "s" else "".join(
                        part if isinstance(part, str) else HOLE for part in node[1])
                    named.setdefault(path, set()).update(
                        name for name in _NAMED_SQL.findall(text) if name not in self.known)
                if node[0] != "c":
                    continue
                callee = module.nodes[node[1]]
                if callee[0] == "." and callee[2] in ("materialized", "notMaterialized"):
                    # .with((cte) => cte('recent').materialized(), ...)
                    made = module.nodes[callee[1]]
                    if made[0] == "c" and made[2] and (name := module.nodes[made[2][0]])[0] == "s":
                        named.setdefault(path, set()).add(name[1])
                if not node[2]:
                    continue
                first = module.nodes[node[2][0]]
                if callee[0] != "." or first[0] != "s":
                    continue
                if callee[2] in ("with", "withRecursive") and len(node[2]) == 2 \
                        and module.nodes[node[2][1]][0] != "o":
                    named.setdefault(path, set()).add(re.split(r"[\s(]", first[1].strip())[0])
                elif _KYSELY.get(callee[2]) == WRITE:
                    written.add(re.split(r"\s", first[1].strip())[0])
        return named, written

    def _add(self, name: str, path: str, made: dict, model: str, derived: bool = False) -> str:
        self.known.setdefault(name, Table(name, path, made["line"], model, derived, (
            (path, made["name"], made["line"], made["end"]),)))
        return name

    def _prisma_schema(self, path: str, text: str) -> None:
        found = [(m[1], m[2], text.count("\n", 0, m.start()) + 1, text.count("\n", 0, m.end()) + 1)
                 for m in re.finditer(r"^model\s+(\w+)\s*\{(.*?)^\s*\}", text, re.M | re.S)]
        names = {model for model, *_ in found}
        for model, body, line, end in found:
            given = re.search(r'@@map\(\s*(?:name:\s*)?"([^"]+)"', body)
            self.models[model[:1].lower() + model[1:]] = model
            self.mapped[model] = self._add(given[1] if given else model, path,
                                           {"name": model, "line": line, "end": end}, model)
            self.related.setdefault(model, {}).update(
                (m[1], m[2]) for m in re.finditer(r"^\s*(\w+)\s+(\w+)", body, re.M) if m[2] in names)

    def _made(self, path: str, made: dict) -> None:
        number = made["value"]
        for value in self.project.eval(path, number):
            if value.kind != "ext" or value.index < 0:
                continue
            node = self.project.node(value.path, value.index)
            if node[0] != "c" or not node[2]:
                continue
            root, _, last = value.name.removesuffix("()").rpartition(".")
            if value.name.startswith("drizzle-orm/") and (
                    last in _DRIZZLE or last.endswith("TableCreator()")):
                name = self.text(value.path, node[2][0])
                self.made[value.path, value.index] = self.called[made["name"]] = self._add(
                    name, path, made, made["name"], last.endswith("()"))
            elif root.startswith("mongoose") and last == "model":
                name = self.text(value.path, node[2][0])
                plural = name if name == DYNAMIC else name.lower().removesuffix("s") + "s"
                self.made[value.path, value.index] = self._add(plural, path, made, name, True)

    def _entity(self, path: str, number: int, made: dict) -> None:
        for mark in made.get("marks", ()):
            node = self.project.node(path, mark)
            if node[0] != "c" or not any(
                    v.kind == "ext" and v.name.rpartition(".")[2] in ("Entity", "ViewEntity")
                    and re.match(r"typeorm|@mikro-orm", v.name)
                    for v in self.project.eval(path, node[1])):
                continue
            names = []
            for part in node[2]:
                kind = self.project.node(path, part)
                given = kind[1].get("name", kind[1].get("tableName")) if kind[0] == "o" else part
                names += [self.text(path, given)] if given is not None else []
            self.classes[path, number] = self._add(
                names[0] if names else _snake(made["name"]), path, made, made["name"], not names)

    # --- texts

    def text(self, path: str, number: int) -> str:
        """The one text an expression is, with the unknown parts named."""
        found = self.texts(path, number)
        return found[0].replace(HOLE, DYNAMIC) if len(found) == 1 else DYNAMIC

    def texts(self, path: str, number: int, given: bool = False) -> list[str]:
        """What an expression may read, ``HOLE`` for what is not known."""
        key = path, number, given
        if key not in self._read:
            self._read[key] = [HOLE]  # for one that is part of itself
            found: dict[str, None] = {}
            for at in self.project.origins(path, number, given):
                found.update(dict.fromkeys(self._texts(*at, given)))
                if len(found) > _MOST:
                    found = {HOLE: None}
                    break
            self._read[key] = list(found) or [HOLE]
        return self._read[key]

    def _texts(self, path: str, number: int, given: bool) -> list[str]:
        node = self.project.node(path, number)
        kind = node[0]

        def of(part: int) -> list[str]:
            if names := self.tables(path, part):  # sql`... ${users} ...`
                return sorted(names)
            return self.texts(path, part, given)

        if kind == "s":
            return [node[1]]
        if kind == "n":
            return [str(node[1])]
        if kind in ("t", "+"):
            parts = [[p] if isinstance(p, str) else of(p) for p in (
                node[1] if kind == "t" else node[1:])]
            many = 1
            for i, part in enumerate(parts):
                many *= len(part)
                if many > _MOST:
                    parts[i], many = [HOLE], many // len(part)
            return ["".join(p) for p in product(*parts)]
        if kind == "&&":
            return ["", *of(node[2])]
        if kind == "c":
            if len(node[2]) == 1 and self.project.node(path, node[2][0])[0] == "t" \
                    and not self._functions(path, node[1]):
                return of(node[2][0])  # sql`...`
            called = self.project.node(path, node[1])
            if called[0] == "." and called[2] == "join":
                parts = [None if p is None else (at, p) for at, n in self.project.origins(path, called[1])
                         for p in (self.project.node(at, n)[1] if self.project.node(at, n)[0] == "a" else [None])]
                if parts and None not in parts:
                    between = self.texts(path, node[2][0], given)[0] if node[2] else ","
                    return [between.join(self.texts(*p, given)[0] for p in parts)]
                return [HOLE]
            if called[0] == "." and called[2] in _SAME_TEXT:
                return of(called[1])
            back = [text for value in self._functions(path, node[1]) for r in
                    (self.project.unit_of(value) or {"returns": ()})["returns"]
                    for text in self.texts(value.path, r, given)]
            return back or [HOLE]
        return [HOLE]

    def _functions(self, path: str, number: int) -> list[Value]:
        return [v for v in self.project.eval(path, number) if v.kind in ("def", "fn")]

    # --- what a call does

    def tables(self, path: str, number: int) -> set[str]:
        """The tables an expression stands for."""
        found = set()
        for value in self.project.eval(path, number):
            if value.kind == "ext" and (value.path, value.index) in self.made \
                    and value.name.endswith("()"):
                found.add(self.made[value.path, value.index])
            elif value.kind in ("def", "inst") and value.path in self.project.modules \
                    and value.index >= 0:
                found |= {self.classes[k] for k in self.project.line(value.key) if k in self.classes}
        return found

    def named(self, path: str) -> set[str]:
        """Parts of queries that this file gives a name: no tables."""
        return self._named.get(path, set())

    def sql(self, path: str, number: int, called: str) -> list[str]:
        """The SQL a call is given."""
        node = self.project.node(path, number)
        if called in _LOGS:
            return []
        parts = list(node[2])
        for part in node[2]:
            if (inner := self.project.node(path, part))[0] == "o":
                parts += [inner[1][k] for k in ("sql", "text", "query") if k in inner[1]]
        return [text for part in parts if self.project.node(path, part)[0] not in ("o", "f", "a")
                for text in self.texts(path, part) if looks_like_sql(text)]

    def uses(self, path: str, number: int, called: str) -> Iterator[tuple[str, str]]:
        """How a call uses which table, by way of a library."""
        node = self.project.node(path, number)
        callee = self.project.node(path, node[1])
        if callee[0] != ".":
            if node[2] and self._ext(path, node[1], r"\.?/?knex(?:\.(?:default|knex))?\(\)|knex\.Knex\(\)"):
                yield self._built(path, number), self.text(path, node[2][0])
            return
        base, op = callee[1], callee[2]
        inner = self.project.node(path, base)
        if inner[0] == "." and inner[2] in self.models and op in _PRISMA_READS | _PRISMA_WRITES:
            if not any(v.kind != "ext" for v in self.project.eval(path, base)):
                model = self.models[inner[2]]
                yield WRITE if op in _PRISMA_WRITES else READ, self.mapped[model]
                for part in node[2][:1]:
                    yield from self._nested(path, part, model, False)
                return
        first = node[2][0] if node[2] else None
        if op in _KYSELY and first is not None:
            for text in self._listed(path, first):
                if text not in self._named.get(path, ()):
                    yield _KYSELY[op], text
        if op in _JOINS and first is not None:
            for name in self.tables(path, first):
                yield READ, name
            if self.project.node(path, first)[0] == "s" and self._ext(path, base, r".*(?:knex|kysely).*"):
                name = re.split(r"\s+(?:as\s+)?", self.text(path, first), flags=re.I)[0]
                if name not in self._named.get(path, ()):
                    yield READ, name
        if op in ("from", "insert", "update", "delete", "$count", "into", "table") and first is not None:
            for name in self.tables(path, first):
                yield (WRITE if op not in ("from", "$count") else self._built(path, number)
                       if name in self.classes.values() else READ), name
            if op in ("from", "into", "table") and self.project.node(path, first)[0] in ("s", "d", "i", ".") \
                    and self._ext(path, base, r".*(?:supabase|knex).*"):
                yield self._built(path, number), self.text(path, first)
        if op in ("findMany", "findFirst") and inner[0] == "." and inner[2] in self.called \
                and self.project.node(path, inner[1])[0:3:2] == [".", "query"]:
            yield READ, self.called[inner[2]]
            for at, n in self.project.origins(path, first) if first is not None else ():
                if (given := self.project.node(at, n))[0] == "o" and "with" in given[1] \
                        and (asked := self.project.node(at, given[1]["with"]))[0] == "o":
                    yield from ((READ, self.called[k]) for k in asked[1] if k in self.called)
        if op in _MONGOOSE_READS | _MONGOOSE_WRITES:
            for value in self.project.eval(path, base):
                if value.kind == "ext" and value.name.startswith("mongoose") and (
                        value.path, value.index) in self.made:
                    yield WRITE if op in _MONGOOSE_WRITES else READ, self.made[value.path, value.index]
        if op in _ORM_READS | _ORM_WRITES and self.classes and self._ext(
                path, base, r"(?:typeorm|@mikro-orm|@nestjs/typeorm).*"):
            how = WRITE if op in _ORM_WRITES else READ
            entities = self._entities(path, base)
            if not entities and first is not None:  # manager.save(User, ...)
                entities = {v.key for v in self.project.eval(path, first)
                            if v.kind in ("def", "inst") and v.key in self.classes}
            for entity in sorted(entities):
                yield how, self.classes[entity]
                for part in node[2]:
                    yield from self._relations(path, part, entity)
        if "Join" in op and first is not None and self.classes:
            entity, _, field = self.text(path, first).rpartition(".")
            for owner in self._entities(path, base) if entity else ():
                yield from ((READ, name) for name in self._field(owner, field))

    def _ext(self, path: str, number: int, pattern: str) -> bool:
        return any(v.kind == "ext" and re.fullmatch(pattern, v.name, re.I)
                   for v in self.project.eval(path, number))

    def _built(self, path: str, number: int) -> str:
        """Whether a query built call by call writes in the end."""
        if path not in self._around:
            self._around[path] = {node[1]: i for i, node in enumerate(
                self.project.modules[path].nodes) if node[0] in (".", "c") and isinstance(node[1], int)}
        above, names = self._around[path], set()
        for step in (above.get, lambda at: self.project.node(path, at)[1]):
            at = number
            while (at := step(at)) is not None and (node := self.project.node(path, at))[0] in ("c", "."):
                if node[0] == ".":
                    names.add(node[2])
        return WRITE if names & _BUILT_WRITES else READ

    def _listed(self, path: str, number: int) -> list[str]:
        node = self.project.node(path, number)
        parts = node[1] if node[0] == "a" else [number]
        return [re.split(r"\s+(?:as\s+)?", self.text(path, p), flags=re.I)[0] for p in parts]

    def _nested(self, path: str, number: int, model: str, writing: bool,
                depth: int = 0) -> Iterator[tuple[str, str]]:
        """Models read or written along with the one asked for."""
        for at, n in self.project.origins(path, number) if depth < 8 else ():
            node = self.project.node(at, n)
            for part in node[1] if node[0] == "a" else ():
                yield from self._nested(at, part, model, writing, depth + 1)
            for name, part in node[1].items() if node[0] == "o" else ():
                if name in ("data", "create", "update"):
                    yield from self._nested(at, part, model, True, depth + 1)
                elif other := self.related.get(model, {}).get(name):
                    if self.project.node(at, part) == ["k", "false"]:
                        continue
                    asked = {k for p, i in self.project.origins(at, part)
                             if (o := self.project.node(p, i))[0] == "o" for k in o[1]}
                    yield WRITE if writing and asked & _NESTED_WRITES else READ, self.mapped[other]
                    yield from self._nested(at, part, other, writing, depth + 1)
                else:
                    yield from self._nested(at, part, model, writing, depth + 1)

    def _entities(self, path: str, number: int, depth: int = 0) -> set[tuple[str, int]]:
        """The classes a repository or query is about."""
        found: set[tuple[str, int]] = set()
        node = self.project.node(path, number)
        if depth > 12:
            return found
        if node[0] in ("c", "of"):
            for part in node[2]:
                found |= {v.key for v in self.project.eval(path, part)
                          if v.kind in ("def", "inst") and v.key in self.classes}
            if found:
                return found
        if node[0] in (".", "c") and (found := self._entities(path, node[1], depth + 1)):
            return found
        for value in self.project.eval(path, number):
            if value.kind == "ext" and value.index >= 0 and (value.path, value.index) != (path, number):
                found |= self._entities(value.path, value.index, depth + 1)
        return found

    def _field(self, entity: tuple[str, int], name: str) -> set[str]:
        """The table behind a field of an entity."""
        found = set()
        for owner in self.project.line(entity):
            for number in self.project.definition(owner).get("fields", {}).get(name, ()):
                found |= self.tables(owner[0], number)
                for value in self.project.eval(owner[0], number):
                    if value.kind == "list" and (node := self.project.node(
                            value.path, value.index))[0] == "list":
                        found |= self.tables(value.path, node[1])
        return found

    def _relations(self, path: str, number: int, entity: tuple[str, int]) -> Iterator[tuple[str, str]]:
        node = self.project.node(path, number)
        if node[0] == "o" and "relations" in node[1]:
            asked = self.project.node(path, node[1]["relations"])
            names = list(asked[1]) if asked[0] == "o" else [
                self.text(path, p) for p in asked[1]] if asked[0] == "a" else []
            for name in names:
                yield from ((READ, table) for table in self._field(entity, name.partition(".")[0]))
