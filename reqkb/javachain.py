"""Call chains of Java, in the form chain.py gives for Python.

javaroutes.py finds where they start and javatables.py what is done with
tables; here the methods in between are followed. A method is a step for
each kind of object it runs for, as one written in a base class may do
something else in each class below; steps doing the same are one.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import NamedTuple

from .chain import ASYNC, BEFORE, CALL, CANDIDATES, FRAMEWORK, MENTION, OVERRIDE, REFERENCE, REQUEST, SURE as SURE_WAYS, \
    _SHOWN_SQL, Table
from .interfaces import DYNAMIC
from .javaaround import Advice, Around, matches
from .javaproject import BELOW, ONE_OF, JavaProject, JType, Target, is_test_file
from .javaread import JavaModule
from .javaroutes import JavaRoute, JavaRoutes
from .javatables import JavaTables, Statement, plain
from .routes import ANY
from .sqltables import HOLE, looks_like_sql, tables_in

_COMMON = set("""get set put add remove contains containsKey size isEmpty stream forEach map filter collect toString
equals hashCode compareTo iterator next hasNext close write read append length substring split trim replace matches
format valueOf parse name ordinal values build builder of then apply accept test run call execute submit start stop
send log info debug warn error clear keySet entrySet getKey getValue getName getId getType getCode getMessage
toList sort sorted join concat""".split())
_RUNNERS = {"execute", "submit", "schedule", "scheduleAtFixedRate", "scheduleWithFixedDelay", "runAsync",
            "supplyAsync", "invokeAll", "Thread"}
_NO_SQL, _NO_BODY = "没有找到它的 SQL", "没有找到实现"
_NESTED = 5  # levels of type arguments kept, as in A<B<C>>
_AHEAD = 30  # objects made by the fields of objects, looked at ahead
# Interfaces that something writes the code of when the program is built.
_GENERATED = ("org.mapstruct.",)


class Place(NamedTuple):
    path: str
    method: int  # -1 for a statement of XML
    on: JType
    name: str = ""  # of the statement: its namespace and id


def _shallow(kind: JType, depth: int = _NESTED) -> JType:
    """Without type arguments nested deeper than people write them: code that
    makes a Box<List<T>> inside of Box<T> would give a new type every time."""
    return kind._replace(args=tuple(a and _shallow(a, depth - 1) for a in kind.args) if depth else ())


@dataclass
class _Step:
    calls: dict[Place, tuple[int, str]] = field(default_factory=dict)
    tables: dict[tuple[str, str, str], set[int]] = field(default_factory=dict)
    sql: dict[tuple[int, str], None] = field(default_factory=dict)
    unknown: dict[tuple[int, str, bool], None] = field(default_factory=dict)


class _Reader:
    def __init__(self, project: JavaProject, tables: JavaTables, routes: JavaRoutes) -> None:
        self.project, self.tables, self.routes = project, tables, routes
        self.done: dict[Place, _Step] = {}
        self.ahead: list[Place] = []  # first values of fields being read
        self.listeners = self._listeners()
        self.asked = self._by_request()
        self.around = Around(project)
        self.advice: list[Advice] = []
        self.beans_of: dict[str, list[str]] = {}  # an interface of a framework -> those that implement it

    # --- before anything is read ------------------------------------------------------

    def _listeners(self) -> dict[str, list[Target]]:
        """By class of event, the methods told of it."""
        project, found = self.project, {}
        for key in project.types:
            if is_test_file(project.paths[key]) or project.is_abstract(key):
                continue
            on = JType(key, exact=True)
            for target, path, marks, _ in project.marked(key):
                method, listed = project.of(target), project.annotations(marks)
                given = listed.get("EventListener", listed.get("TransactionalEventListener"))
                if given is None:
                    continue
                values = [v for value in given.values() for node in [project.node(path, value)]
                          for v in (node[1] if node[0] == "arr" else [value])]
                types = [t.args[0] for value in values if (t := project.eval(path, value, on))
                         and t.name == "Class" and t.args] or ([self._first(target)] if method["params"] else [])
                for one in types:
                    if one and one.ours:
                        found.setdefault(one.name, []).append(target)
            for above in project.external(on):
                if above.last == "ApplicationListener" and above.args and above.args[0] and above.args[0].ours:
                    found.setdefault(above.args[0].name, []).extend(project.look_up(on, "onApplicationEvent", None))
        return found

    def _first(self, target: Target) -> JType | None:
        """The type of what a method is given first."""
        project = self.project
        owner = project.as_type(target.on, target.owner) or JType(target.owner)
        return project.type_of(project.of(target)["params"][0][0], target.path,
                               project.types[owner.name]["name"], project.bound(owner))

    def _by_request(self) -> dict[tuple[str, str], list[Target]]:
        found: dict[tuple[str, str], list[Target]] = {}
        for route in self.routes.routes:
            if route.handler is not None and route.kind == "http":
                found.setdefault((route.method, _shape_of(route.url)), []).append(route.handler)
        return found

    # --- one step -----------------------------------------------------------------------

    def place(self, target: Target) -> Place:
        on = target.on
        if on.name == target.owner and not self.project.concretes(on.name):
            on = on._replace(exact=True)
        return Place(target.path, target.method, _shallow(on._replace(dims=0)))

    def read(self, place: Place) -> _Step:
        if place in self.done:
            return self.done[place]
        step = self.done[place] = _Step()  # empty for those it leads to, if they lead back here
        if place.method < 0:
            self._statement(step, place)
            return step
        method = self.project.method(place.path, place.method)
        if not method["body"]:
            self._without_body(step, place, method)
            return step
        given_to = self._given_to(place.path, method)
        for target, how in self._made(self.project.implied(
                Target(place.path, place.method, self.project.home[place.path, place.method], place.on))):
            self._lead(step, self.place(target), method["at"], CANDIDATES if how == ONE_OF else CALL)
        for number in method["uses"]:
            self._use(step, place, method, number, given_to.get(number))
        step.calls.pop(place, None)
        return step

    # --- what Spring runs without a call ----------------------------------------------------

    def surround(self) -> None:
        """Interceptors, filters and what makes the values of parameters come
        before the endpoints they are for,
        aspects with the methods they are for; of all these only those that
        use tables."""
        found = [one for one in self.around.advice() if self._uses_tables(one.target)]
        self.done.clear()  # read without them
        self.advice = found
        hooks = [(hook, tuple(t for t in hook.targets if self._uses_tables(t))) for hook in self.around.hooks()]
        resolvers = [one._replace(targets=tuple(t for t in one.targets if self._uses_tables(t)))
                     for one in self.around.resolvers()]
        for route in self.routes.routes:
            if route.handler is not None:
                route.before += [t for t in self._aspects(route.handler) if t not in route.before]
            if route.kind != "http" or route.framework != "Spring":
                continue
            front = self.routes.front(route.path)
            url = route.url.removeprefix(front) if front != "/" else route.url
            for hook, targets in hooks:
                if targets and (not hook.only or matches(hook.only, url)) and not matches(hook.never, url) \
                        and self.around.together(hook.home, route.path):
                    route.before += [t for t in targets if t not in route.before]
            for one in resolvers if route.handler is not None else ():
                if one.targets and self.around.together(one.home, route.path) and self.around.resolves(one, route.handler):
                    route.before += [t for t in one.targets if t not in route.before]

    def _uses_tables(self, target: Target) -> bool:
        waiting, seen = [self.place(target)], set()
        while waiting:
            place = waiting.pop()
            if place not in seen:
                seen.add(place)
                step = self.read(place)
                if step.tables:
                    return True
                waiting += step.calls
        return False

    def _aspects(self, target: Target) -> list[Target]:
        """@Before("@annotation(log)") and the like. Spring gives an object of
        its own only for beans, and only calls from outside go by way of it:
        this.save() runs no aspect."""
        method = self.project.of(target)
        if not self.advice or not method["body"] or "public" not in method["mods"] \
                or not self.project.is_bean(self.place(target).on.name):
            return []
        return [one.target for one in self.advice if one.fits(target) and one.target.owner != target.owner
                and self.around.together(one.target.path, target.path)]

    def _advised(self, step: _Step, target: Target, line: int) -> None:
        for one in self._aspects(target):
            self._lead(step, self.place(one), line, FRAMEWORK)

    def _signs_in(self, step: _Step, path: str, line: int, inner: JType | None) -> None:
        """authenticationManager.authenticate(token) asks for the user."""
        if inner is not None and not inner.last.endswith(
                ("AuthenticationManager", "AuthenticationManagerBuilder", "ProviderManager")) or not any(
                name.startswith("org.springframework.security.") for name, _, _ in self.project.modules[path].imports):
            return
        found = []
        for key in self.project.types:
            on = JType(key, exact=True)
            if is_test_file(self.project.paths[key]) or self.project.is_abstract(key) \
                    or not self.around.together(self.project.paths[key], path):
                continue
            above = {t.last for t in self.project.external(on)}
            name = "loadUserByUsername" if above & {"UserDetailsService", "UserDetailsManager"} else \
                "authenticate" if "AuthenticationProvider" in above else ""
            found += [t for t in self.project.look_up(on, name, None) if self.project.of(t)["body"]] if name else []
        for target in found:
            self._lead(step, self.place(target), line, FRAMEWORK if len(found) == 1 else CANDIDATES)

    def _own_bean(self, step: _Step, path: str, line: int, inner: JType, name: str, args: list, on: JType) -> None:
        """A call of an interface of a framework, such as UserDetailsService,
        that a bean of the project implements."""
        project = self.project
        if not any((every or full.endswith("." + inner.last)) and not full.startswith(("java.", "javax."))
                   for full, static, every in project.modules[path].imports if not static):
            return
        if inner.last not in self.beans_of:
            self.beans_of[inner.last] = [
                key for key in project.types if project.is_bean(key) and not project.is_abstract(key)
                and not is_test_file(project.paths[key])
                and any(t.last == inner.last for t in project.external(JType(key)))]
        found = [t for key in self.beans_of[inner.last] if self.around.together(project.paths[key], path)
                 for t in project.look_up(JType(key, exact=True), name, project.args(path, args, on)) if project.of(t)["body"]]
        for target in found:
            self._lead(step, self.place(target), line, CALL if len(found) == 1 else CANDIDATES)

    def _made(self, targets: list[tuple[Target, str]], depth: int = 0) -> Iterator[tuple[Target, str]]:
        """Without constructors that do nothing, but with what they imply."""
        for target, how in targets:
            made = self.project.of(target)
            if made["name"] == "<fields>":
                place = self.place(target)
                if place in self.ahead or len(self.ahead) >= _AHEAD:  # not known yet
                    yield target, how
                    continue
                self.ahead.append(place)
                step = self.read(place)  # most only make a list or the like
                self.ahead.pop()
                if step.calls or step.tables or step.sql or any(not common for *_, common in step.unknown):
                    yield target, how
            elif made["name"] == "<init>" and not made["uses"]:
                if depth < 20:  # not without end where classes extend each other
                    yield from self._made(self.project.implied(target), depth + 1)
            else:
                yield target, how

    def _given_to(self, path: str, method: dict) -> dict[int, int]:
        found = {}
        for number in method["uses"]:
            node = self.project.node(path, number)
            if node[0] in ("c", "new"):
                found.update(dict.fromkeys(node[3] if node[0] == "c" else node[2], number))
        return found

    def _statement(self, step: _Step, place: Place) -> None:
        """SQL of a mapper's XML, by the line where the statement starts."""
        space, _, name = place.name.rpartition(".")
        one = self.tables.statements[space][name]
        self._sql(step, one.line, one.sql, tables_in(one.sql))
        for line, asked in one.selects:
            full = asked if "." in asked else f"{space}.{asked}"
            if to := self.statement(full):
                self._lead(step, to, line or one.line, FRAMEWORK)

    def statement(self, full: str) -> Place | None:
        space, _, name = full.rpartition(".")
        one = self.tables.statements.get(space, {}).get(name)
        return Place(one.path, -1, JType(""), full) if one else None

    def _without_body(self, step: _Step, place: Place, method: dict) -> None:
        """A method of an interface, or one that classes below write."""
        project = self.project
        home = project.home[place.path, place.method]
        line, target = method["at"], Target(place.path, place.method, home, place.on)
        names = project.annotations(project.types[home]["annotations"]).keys()
        real = [t for t in project.implementations(target) if not is_test_file(t.path)]
        part = not real and home != place.on.name and self.tables.row_of(place.on)
        if part:
            # A part of a repository that the project writes: Spring Data joins them.
            whole = project.as_type(place.on, home) or JType(home)
            real = [t for t in project.implementations(target._replace(on=whole)) if not is_test_file(t.path)]
        if (asked := self.routes.remote.get((place.path, place.method))) is not None:
            controls = [t for t in real if self.routes._controls(t.on.name)]
            found = controls or list(dict.fromkeys(
                t for verb, url in asked for way in dict.fromkeys((verb, ANY))
                for t in self.asked.get((way, _shape_of(url)), ())))
            for to in found:
                self._lead(step, self.place(to), line, REQUEST if len(found) == 1 else CANDIDATES)
            if not found:
                for verb, url in asked:
                    step.unknown[line, f"{verb} {url}（请求别的服务，这个仓库里没有找到这个接口）", False] = None
            return
        for to in real:
            self._lead(step, self.place(to), line, CALL if len(real) == 1 else CANDIDATES)
            if project.types[home]["kind"] == "interface":
                self._advised(step, to, line)
        full = [f"{project.modules[project.paths[t.name]].package}.{project.types[t.name]['name']}"
                for t in project.lineage(place.on) if t.ours]
        for name in dict.fromkeys(full):
            if to := self.statement(f"{name}.{method['name']}"):
                self._lead(step, to, line, CALL)
                return
        known = self.tables.declared(place.on.name, place.path, place.method) \
            if place.on.ours and not (part and real) else None
        if known is not None:
            uses, sql = known
            for at, text in sql:
                self._sql(step, at, text, [])
            for table, how in uses:
                self._table(step, sql[0][0] if sql else line, table, how, "sql" if sql else "orm")
        for name, given, at in method["annotations"]:
            if name.endswith("Provider"):
                self._provided(step, place, given, at, method["name"])
        if known is None and not real:
            uses = list(self.tables.ready_made(place.on, method["name"])) if home == place.on.name else []
            for table, how in uses:
                self._table(step, line, table, how, "orm")
            if not uses and not self._written_by_tools(home):
                is_mapper = "Mapper" in names or home in self.tables.mapped or any(
                    t.last == "BaseMapper" for t in project.external(place.on))
                step.unknown[line, f"{project.qualname(place.path, place.method)}（"
                                   f"{_NO_SQL if is_mapper else _NO_BODY}）", False] = None

    def _written_by_tools(self, home: str) -> bool:
        path = self.project.paths[home]
        made = self.project.types[home]
        # One nested in a class, or marked so, is there for lambdas.
        if made["kind"] == "interface" and len(made["methods"]) == 1 and (
                made["around"] or "FunctionalInterface" in self.project.annotations(made["annotations"])):
            return True
        near = [path, *(self.project.paths[k] for k in self.project.below.get(home, ()))]
        return any(n.startswith(_GENERATED) for p in near for n, _, _ in self.project.modules[p].imports)

    def _provided(self, step: _Step, place: Place, given: dict, line: int, name: str) -> None:
        """SQL that a method puts together: @SelectProvider(type = …, method = …)"""
        project = self.project
        types = project.args(place.path, [given[k] for k in ("type", "value") if k in given], place.on)
        named = project.text(place.path, given["method"], place.on) if "method" in given else name
        for one in types:
            if one and one.args and one.args[0] and one.args[0].ours:
                for target in project.look_up(one.args[0], named, None):
                    self._lead(step, self.place(target), line, FRAMEWORK)
                    made = project.of(target)
                    for number in made["results"]:
                        for text in project.texts(target.path, number, target.on, 0, made["adds"]):
                            if (text := plain(text)) and looks_like_sql(text):
                                self._sql(step, line, text, tables_in(text))

    def _lead(self, step: _Step, to: Place, line: int, way: str) -> None:
        old = step.calls.get(to)
        if old is None or old[1] not in SURE_WAYS and way in SURE_WAYS:
            step.calls[to] = line, way

    def _table(self, step: _Step, line: int, table: str, how: str, by: str) -> None:
        if how == MENTION and any(t == table and h != MENTION for t, h, _ in step.tables):
            return
        step.tables.setdefault((table, how, by), set()).add(line)

    def _sql(self, step: _Step, line: int, text: str, uses: Iterable[tuple[str, str]]) -> None:
        shown = text.replace(HOLE, DYNAMIC).strip()
        step.sql[line, shown if len(shown) <= _SHOWN_SQL else shown[:_SHOWN_SQL] + " …"] = None
        for table, how in uses:
            self._table(step, line, table, how, "sql")

    def _use(self, step: _Step, place: Place, method: dict, number: int, given_to: int | None) -> None:
        project, path, on = self.project, place.path, place.on
        kind, *rest = project.node(path, number)
        line = rest[2] if kind in ("new", "ref") else rest[3]
        targets = project.targets(path, number, on)
        if kind == "new" or kind == "ref" and rest[1] == "<init>":
            made = project.eval(path, number, on) if kind == "new" else project.referred(path, rest[0], on)
            if made and made.ours and not made.dims:
                targets = [*targets, *project.defaults(made.name, made._replace(exact=True, seen=""))]
        for target, how in self._made(targets):
            if is_test_file(target.path):
                continue
            made = project.of(target)
            if kind != "new" and self._accessor(target, made):
                self._related(step, line, target.on, target)
                continue
            way = {ONE_OF: CANDIDATES, BELOW: OVERRIDE}.get(how, CALL)
            marks = project.annotations(made["annotations"]).keys() | project.annotations(
                project.types[target.owner]["annotations"]).keys()
            if way == CALL and ("Async" in marks or not made["body"] and self._runs_later(target)):
                way = ASYNC
            elif kind == "ref" and way == CALL and given_to is not None and project.targets(path, given_to, on):
                way = REFERENCE
            self._lead(step, self.place(target), line, way)
            if kind != "new" and rest[0] is not None and project.node(path, rest[0])[0] not in ("this", "super"):
                self._advised(step, target, line)
        if kind == "new":
            self._handed_over(step, path, rest[0][0] if rest[0] else "", rest[1], line, on)
            return
        if targets:
            return
        if kind == "ref":
            inner = project.referred(path, rest[0], on)
            if inner and inner.ours:
                for table, how in self.tables.ready_made(inner, rest[1]):
                    self._table(step, line, table, how, "orm")
            return
        obj, name, args = rest[0], rest[1], rest[2]
        if name.startswith("<"):
            return
        inner = on if obj is None else project.eval(path, obj, on) or project.class_named(path, obj, on)
        if inner is not None and inner.ours:
            uses = list(self.tables.ready_made(inner, name))
            for table, how in uses:
                self._table(step, line, table, how, "orm")
            if uses:
                return
            if not args and (found := project.property(inner, name)):
                self._relation(step, line, inner, found)
                return
        if name == "publishEvent":
            for one in project.args(path, args[:1], on):
                for above in project.lineage(one) if one else ():
                    for target in self.listeners.get(above.name, ()):
                        self._lead(step, self.place(target), line, FRAMEWORK)
                        self._advised(step, target, line)
            return
        if name == "authenticate" and len(args) == 1:
            self._signs_in(step, path, line, inner)
        elif inner is not None and not inner.ours:
            self._own_bean(step, path, line, inner, name, args, on)
        if name in _RUNNERS:
            self._handed_over(step, path, name, args, line, on)
        if args and inner is not None and inner.last in ("SqlSession", "SqlSessionTemplate"):
            for text in project.texts(path, args[0], on):
                if to := self.statement(text):
                    self._lead(step, to, line, CALL)
        uses, texts = self.tables.handed(path, number, inner, name, args, on, method["adds"])
        for text in texts:
            self._sql(step, line, text, [])
        for table, how in uses:
            self._table(step, line, table, how, "sql" if texts else "orm")
        if inner is None and obj is not None and not uses and name in project.names \
                and not self._from_outside(path, obj, on):
            shown = project.dotted(path, obj) or self._called(path, obj)
            step.unknown[line, f"{shown}.{name}", name in _COMMON or bool(re.match(r"(?:get|set|is)[A-Z]", name))] = None

    def _from_outside(self, path: str, number: int, on: JType) -> bool:
        """Whether an unknown object comes from other code that has seen
        nothing of the project, and so is none of its own."""
        project = self.project

        def shown(type_: JType | None) -> bool:
            return type_ is not None and (type_.ours or any(map(shown, type_.args)))

        for _ in range(20):
            kind, *rest = project.node(path, number)
            if kind == "l":
                type_, how, by = project.modules[path].locals[rest[0]]
                if type_ is not None or how not in ("e", "each", "lp"):
                    return False
                number = by[0] if how == "lp" else by
            elif kind == "c":
                if project.targets(path, number, on) or any(map(shown, project.args(path, rest[2], on))):
                    return False
                if rest[0] is None:
                    return False
                inner = project.eval(path, rest[0], on) or project.class_named(path, rest[0], on)
                if inner is not None:
                    return not shown(inner)
                number = rest[0]
            else:
                return False
        return False

    def _called(self, path: str, number: int) -> str:
        kind, *rest = self.project.node(path, number)
        if kind == "c":
            return f"{rest[1]}()"
        return "…"

    def _runs_later(self, target: Target) -> bool:
        """An interface whose every implementation says @Async."""
        real = self.project.implementations(target)
        return bool(real) and all("Async" in self.project.annotations(
            self.project.of(t)["annotations"]) for t in real)

    def _handed_over(self, step: _Step, path: str, name: str, args: list[int], line: int, on: JType) -> None:
        """new Thread(new Work()), pool.submit(work)"""
        if name.rpartition(".")[2] not in _RUNNERS:
            return
        for type_ in self.project.args(path, args, on):
            if type_ and type_.ours:
                for method in ("run", "call"):
                    for target, _ in self.project.runs(type_, method, []):
                        self._lead(step, self.place(target), line, ASYNC)

    def _accessor(self, target: Target, made: dict) -> bool:
        """A method that only gives or keeps a field."""
        return made["body"] and not made["uses"] and (
            made["name"] in ("toString", "hashCode", "equals", "builder", "build")
            or bool(re.match(r"(?:get|set|is|with)[A-Z_]", made["name"]))
            or self.project.types[target.owner]["kind"] == "enum")

    def _related(self, step: _Step, line: int, on: JType, target: Target) -> None:
        name = self.project.of(target)["name"]
        if found := self.project.property(on, name):
            self._relation(step, line, on, found)

    def _relation(self, step: _Step, line: int, on: JType, name: str) -> None:
        """order.getItems(): asks for them, unless they are there already."""
        if self.tables.table(on.name):
            for one in self.tables.relations(on.name):
                if one.name == name and not one.eager:
                    for table in filter(None, (self.tables.table(one.to), one.between)):
                        self._table(step, line, table, MENTION, "orm")


def _shape_of(url: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", url)


def java_chains(modules: dict[str, JavaModule], settings: dict[str, str], texts: dict[str, list[str]]) -> dict:
    """The chains of the Java files, as chain.py has them."""
    project = JavaProject(modules)
    tables = JavaTables(project, settings)
    routes = JavaRoutes(project, tables)
    routes.find()
    reader = _Reader(project, tables, routes)
    reader.surround()
    steps: dict[Place, _Step] = {}
    starts = [reader.place(t) for r in routes.routes for t in (r.handler, *r.before) if t]
    waiting = deque(starts)
    while waiting:
        place = waiting.popleft()
        if place not in steps:
            steps[place] = step = reader.read(place)
            waiting += step.calls
    same = _alike(steps)
    number: dict[Place, int] = {}
    kept: list[Place] = []
    waiting = deque(starts)
    seen = {}
    while waiting:
        place = waiting.popleft()
        if place in number:
            continue
        if same[place] not in seen:
            seen[same[place]] = len(kept)
            kept.append(place)
        number[place] = seen[same[place]]
        waiting += steps[place].calls
    used = {name for place in kept for name, _, _ in steps[place].tables}
    unsupported, known = routes.frameworks()
    return {
        "routes": [_route(r, project, *(number[reader.place(t)] if t else None for t in (r.handler, *r.before)))
                   for r in routes.routes],
        "steps": [_shape(project, tables, place, steps[place], number, texts) for place in kept],
        "tables": {name: tables.known.get(name) or tables.known.get(name.rpartition(".")[2]) or Table(name)
                   for name in sorted(used)},
        "unclear": sorted(routes.unclear), "unsupported": unsupported, "frameworks": known}


def _alike(steps: dict[Place, _Step]) -> dict[Place, int]:
    """A number for each step, the same for those of one method that do the
    same, also by way of others."""
    groups: dict[Place, int] = {}
    first: dict[tuple, int] = {}
    for place in steps:
        groups[place] = first.setdefault((place.path, place.method, place.name), len(first))
    while True:
        found: dict[tuple, int] = {}
        new = {}
        for place, step in steps.items():
            key = groups[place], tuple(sorted({(groups[to], *how) for to, how in step.calls.items()})), \
                tuple(sorted(step.tables)), tuple(step.sql), tuple(step.unknown)
            new[place] = found.setdefault(key, len(found))
        if len(found) == len(set(groups.values())):
            return new
        groups = new


def _route(route: JavaRoute, project: JavaProject, handler: int | None, *before: int) -> dict:
    return {"method": route.method, "url": route.url, "framework": route.framework, "kind": route.kind,
            "trigger": route.trigger, "path": route.path, "line": route.line, "handler": handler,
            "around": [{"to": to, "line": project.of(t)["at"], "path": t.path, "way": BEFORE}
                       for t, to in zip(route.before, before)],
            "unknown": [*route.unknown, *([] if route.handler else ["没有找到处理它的函数"])]}


def _calls(step: _Step, number: dict[Place, int]) -> Iterator[dict]:
    seen = set()
    for to, (line, way) in sorted(step.calls.items(), key=lambda item: item[1][0]):
        if (number[to], way) not in seen:
            seen.add((number[to], way))
            yield {"to": number[to], "line": line, "way": way}


def _shape(project: JavaProject, tables: JavaTables, place: Place, step: _Step, number: dict[Place, int],
           texts: dict[str, list[str]]) -> dict:
    if place.method < 0:
        space, _, name = place.name.rpartition(".")
        one: Statement = tables.statements[space][name]
        name, start, end = f"{space.rpartition('.')[2]}.{name}", one.line, one.end
    else:
        method = project.method(place.path, place.method)
        name, start, end = project.qualname(place.path, place.method), method["line"], method["end"]
    return {
        "name": name, "path": place.path, "line": start, "end": end,
        "code": "\n".join(texts.get(place.path, [])[start - 1:end]),
        "calls": list(_calls(step, number)),
        "tables": [{"line": min(at), "how": how, "table": table, "by": by}
                   | ({"lines": sorted(at)} if len(at) > 1 else {})
                   for (table, how, by), at in sorted(step.tables.items(), key=lambda i: (min(i[1]), i[0]))],
        "sql": [{"line": line, "text": text} for line, text in sorted(step.sql)],
        "unknown": [{"line": line, "what": what, "common": common} for line, what, common in sorted(step.unknown)]}
