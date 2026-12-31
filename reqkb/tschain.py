"""Call chains of JavaScript and TypeScript, in the form chain.py gives for Python.

tsroutes.py finds where they start and tstables.py what a call does with
a table; here the functions in between are followed.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from .chain import _SHOWN_SQL, CALL, CANDIDATES, EVENT, REFERENCE, RENDER, SURE, Table
from .entries import COMMAND, PAGE
from .interfaces import DYNAMIC
from .sqltables import HOLE, READ, tables_in
from .tsproject import EACH, TsProject, Value, read_config
from .tspages import Pages
from .tsrequests import Requests
from .tsroutes import Asked, Finder, Place, TsRoute
from .tsread import TsModule
from .tstables import Tables

# What runs a function it is given, at once or when it is time.
_RUNS = EACH | {"reduce", "sort", "then", "catch", "finally", "transaction", "$transaction", "batch",
                "waitUntil", "setTimeout", "setInterval", "setImmediate", "nextTick", "run", "Promise",
                "from", "call", "apply", "replace", "queueMicrotask", "after"}
# What only keeps it.
_KEEPS = {"push", "unshift", "splice", "add", "set"}
_RENDERS = {"createApp", "createSSRApp", "createElement", "h"}
# Methods that JavaScript's own types have as well.
_COMMON = {name for kind in (
    "at concat entries every fill filter find findIndex findLast flat flatMap forEach includes indexOf "
    "join keys map pop push reduce reverse shift slice some sort splice unshift values",
    "add clear delete get has set size", "charAt charCodeAt endsWith match matchAll normalize padEnd "
    "padStart repeat replace replaceAll search split startsWith substring toLowerCase toString "
    "toUpperCase trim trimEnd trimStart", "then catch finally resolve reject all race",
    "toISOString getTime toJSON valueOf hasOwnProperty bind call apply test exec parse stringify "
    "json text arrayBuffer blob formData send end write read close open on off once emit abort "
    "append encode decode update digest log error warn info debug now next return throw create "
    "assign freeze min max floor round") for name in kind.split()}


_ALL = 10 ** 9  # lines


@dataclass
class _Step:
    calls: dict[Place, tuple[int, str]] = field(default_factory=dict)
    tables: dict[tuple[str, str, str], set[int]] = field(default_factory=dict)
    sql: list[tuple[int, str]] = field(default_factory=list)
    unknown: dict[tuple[int, str, bool], None] = field(default_factory=dict)
    events: dict[Place, str] = field(default_factory=dict)  # that a call waits for


class _Reader:
    def __init__(self, project: TsProject, finder: Finder, tables: Tables, pages: Pages) -> None:
        self.project, self.finder, self.tables, self.pages = project, finder, tables, pages
        self._event: str | None = None  # what the lines being read wait for
        # Functions written where they are used, by the one around them.
        self.inner: dict[str, dict[int, list[int]]] = {}
        self.roots = {(p.path, p.unit) for r in finder.routes for p in (r.handler, *(
            a[0] for a in r.around)) if p is not None and not p.before}
        self.names = {made["name"].rpartition(".")[2] for path in finder.files
                      for made in project.modules[path].definitions
                      if made["type"] in ("function", "method")}
        self.runs_given = self._runs_given()

    def _runs_given(self) -> dict[tuple[str, int], set[int]]:
        """Functions that call what they are given: at which places."""
        found: dict[tuple[str, int], set[int]] = {}
        # What passes it on to functions here, that may only keep it.
        passed: list[tuple[tuple[str, int], int, list[tuple[str, int]], int]] = []
        for path in self.finder.files:
            module = self.project.modules[path]
            places = {v: (i, at) for i, unit in enumerate(module.units)
                      for at, v in enumerate(unit["params"])}
            for unit in module.units:
                for number, _, _, _ in unit["uses"]:
                    node = module.nodes[number]
                    for place, part in enumerate([node[1], *node[2]] if node[0] == "c" else (), -1):
                        inner = module.nodes[part]
                        if inner[0] != "v" or inner[1] not in places:
                            continue
                        i, at = places[inner[1]]
                        callee = module.nodes[node[1]]
                        if place >= 0 and (to := self._units(self.project.eval(path, node[1]))):
                            passed.append(((path, i), at, to, place))
                        elif place < 0 or callee[0] != "." or callee[2] not in _KEEPS:
                            found.setdefault((path, i), set()).add(at)
        more = True
        while more:
            more = False
            for unit, at, to, place in passed:
                if at not in found.get(unit, ()) and any(place in found.get(u, ()) for u in to):
                    found.setdefault(unit, set()).add(at)
                    more = True
        return found

    def units(self, path: str, unit: int) -> list[int]:
        """A function with those unnamed ones in it that nothing else
        starts, and the constants it makes on the way."""
        if path not in self.inner:
            self.inner[path] = by = {}
            for index, made in enumerate(self.project.modules[path].units):
                if made["parent"] is not None and made["kind"] in ("function", "value") and (
                        made["def"] is None or made["kind"] == "value"):
                    by.setdefault(made["parent"], []).append(index)
        found = [unit]
        for at in found:
            found += [i for i in self.inner[path].get(at, ()) if (path, i) not in self.roots]
        return found

    def read(self, place: Place) -> _Step:
        path, step = place.path, _Step()
        if place.unit == 0 and path.endswith(".vue"):
            for unit, line, way, event in self.pages.template(path):
                self._lead(step, unit, line, way, event=event)
        for index in self.units(path, place.unit):
            self._event = self.pages.event(path, index)
            for number, line, via, called in self.project.modules[path].units[index]["uses"]:
                if place.asked is not None:
                    if not (place.start <= line <= place.end) or not self.finder.fits(
                            place.asked, path, index, line) or place.before and not self.finder.passed(
                                path, index, line, place.end + 1, number):
                        continue
                self._use(step, place, number, line, via, called)
        self._event = None
        step.calls.pop(place, None)
        return step

    def rest(self, path: str, unit: int, start: int = 0, end: int = _ALL) -> _Step:
        """What a function, or some lines of it, do for a request that no
        condition on the path or method picks out there."""
        step = _Step()
        looks = [r for r in self.finder.regions(path, unit) if r.about and r.facts
                 and start <= r.start and r.end <= end and (r.start, r.end) != (start, end)]
        for number, line, via, called in self.project.modules[path].units[unit]["uses"]:
            if start <= line <= end and not any(r.start <= line <= r.end for r in looks):
                self._use(step, Place(path, unit), number, line, via, called)
        return step

    def _lead(self, step: _Step, to: tuple[str, int], line: int, way: str,
              asked: Asked | None = None, event: str = "") -> None:
        at = Place(*to)
        if self._event is not None and way in (CALL, RENDER):
            way, event = EVENT, self._event
        if asked is not None and any(r.about for r in self.finder.regions(*to)):
            at = Place(*to, 0, _ALL, asked)  # it looks at the same request
        old = step.calls.get(at)
        if old is None or old[1] not in SURE and way in SURE:
            step.calls[at] = line, way
            step.events.pop(at, None)
            if event:
                step.events[at] = event
        elif event and way == EVENT == old[1] and event not in step.events.get(at, ""):
            step.events[at] = "、".join([*filter(None, [step.events.get(at)]), event])

    def _use(self, step: _Step, place: Place, number: int, line: int, via: str, called: str) -> None:
        path, project = place.path, self.project
        node = project.node(path, number)
        if via in ("base", "decorator") or (path, number) in self.pages.routed:
            return
        if (path, number) in self.pages.mentions:
            way, event = self.pages.mentions[path, number]
            for unit in () if self.pages.handed_in(path, number) else self._units(project.eval(path, number)):
                if not self._within(place, unit):
                    self._lead(step, unit, line, way, event=event)
            if via == "reference":
                return
        if via == "reference":
            if node[0] == ".":
                for value in project.eval(path, node[1]):  # a getter
                    for owner in project.line(value.key) if value.kind in ("inst", "def") and value.index >= 0 else ():
                        method = project.definition(owner).get("members", {}).get(node[2])
                        if method is not None and project.definition((owner[0], method)).get("get"):
                            self._lead(step, (owner[0], project.definition((owner[0], method))["unit"]),
                                       line, CALL)
            if node[0] in ("d", "i", ".", "v"):
                units = self._units(project.eval(path, number))
                for unit in units if len(units) == 1 and not self.pages.handed_in(path, number) else ():
                    if not self._within(place, unit):
                        self._lead(step, unit, line, REFERENCE)
            return
        if node[0] not in ("c", "new", "j"):
            return
        if node[0] == "j":
            for unit in self.pages.component(path, node[1]):
                self._lead(step, unit, line, RENDER)
            for part in node[2].values():
                for unit, event in self._written(path, part):
                    self._lead(step, unit, line, EVENT if event else CALL, event=event)
            return
        callee = project.node(path, node[1])
        values = project.eval(path, node[1])
        if node[0] == "new" or callee[0] == "super":
            values = {v for value in values if value.kind in ("def", "inst")
                      and project.definition(value.key)["type"] == "class"
                      for v in project.member(value._replace(kind="inst"), "constructor")} \
                | {v for v in values if v.kind == "ext"}
        units = [u for u in self._units(values)]
        given = callee[0] == "v" and project.modules[path].variables[callee[1]][3] \
            or self.pages.handed_in(path, node[1])
        if not given:  # what is passed in counts where it is passed
            for unit in units:
                if not self._within(place, unit):
                    self._lead(step, unit, line, CALL if len(units) == 1 else CANDIDATES, place.asked)
        # Functions handed over to be run there and then.
        for index, part in enumerate(node[2]):
            if project.node(path, part)[0] in ("d", "i", ".", "v", "c"):
                handed = self._units(project.eval(path, part))
                runs = any(index in self.runs_given.get(u, ()) for u in units) \
                    or not units and called in _RUNS
                for unit in handed if runs and len(handed) == 1 else ():
                    if not self._within(place, unit):
                        self._lead(step, unit, line, CALL)
        if not units or re.match(r"use[A-Z]", called):  # useQuery({ queryFn: () => ... })
            for part in node[2]:
                for unit, event in self._written(path, part):
                    if not self._within(place, unit):
                        self._lead(step, unit, line, EVENT if event else CALL, event=event)
        if called in _RENDERS and node[2] and not units:
            for unit in self.pages.component(path, node[2][0]):
                self._lead(step, unit, line, RENDER)
        found = False
        if not units or any(v.kind == "ext" for v in values):
            for how, table in self.tables.uses(path, number, called) if node[0] == "c" else ():
                step.tables.setdefault((table, how, "orm"), set()).add(line)
                found = True
        for text in self.tables.sql(path, number, called) if node[0] == "c" else ():
            found = True
            shown = text.replace(HOLE, DYNAMIC).strip()
            if (line, shown[:_SHOWN_SQL]) not in step.sql:
                step.sql.append((line, shown[:_SHOWN_SQL]))
            # Only a text with an unread part may take a name from a WITH that
            # is written elsewhere in the file; a complete one says it itself.
            named = self.tables.named(path) if HOLE in text else set()
            for table, how in tables_in(text):
                if how != READ or table not in named:
                    step.tables.setdefault((table, how, "sql"), set()).add(line)
        if not units and not found and not given and not any(
                v.kind in ("ext", "list", "of list", "fn") for v in values) and called in self.names \
                and callee[0] == ".":
            step.unknown[line, f"{self._shown(path, node[1])}()", called in _COMMON] = None

    def _written(self, path: str, number: int, depth: int = 0) -> Iterator[tuple[tuple[str, int], str]]:
        """The functions written out in an object, with the event."""
        node = self.project.node(path, number)
        for name, part in node[1].items() if node[0] == "o" and depth < 4 else ():
            inner = self.project.node(path, part)
            if inner[0] == "o":
                yield from self._written(path, part, depth + 1)
            elif inner[0] in ("d", "f"):
                event = self.pages.named(name)
                yield from ((u, event) for u in self._units(self.project.eval(path, part)) if u[0] == path
                            and self.project.modules[path].units[u[1]]["parent"] is not None)

    def _within(self, place: Place, unit: tuple[str, int]) -> bool:
        return unit[0] == place.path and unit[1] in self.units(place.path, place.unit)

    def _units(self, values: set[Value] | frozenset[Value]) -> list[tuple[str, int]]:
        return sorted({u for v in values if (u := self.finder.unit(v))})

    def _shown(self, path: str, number: int) -> str:
        node = self.project.node(path, number)
        if node[0] == ".":
            return f"{self._shown(path, node[1])}.{node[2]}"
        if node[0] == "v":
            return self.project.modules[path].variables[node[1]][0] or "…"
        if node[0] in ("d",):
            return self.project.definition((path, node[1]))["name"]
        if node[0] == "i":
            return node[2] if node[2] != "*" else node[1].rpartition("/")[2]
        if node[0] == "g":
            return node[1]
        if node[0] in ("this", "super"):
            return node[0]
        return f"{self._shown(path, node[1])}(…)" if node[0] in ("c", "new") else "…"


def script_chains(modules: dict[str, TsModule], settings: dict[str, str], copies: dict[str, str],
                  texts: dict[str, list[str]]) -> dict:
    """The chains of the JavaScript and TypeScript files, as chain.py has them."""
    project = TsProject(modules, {p: read_config(t) for p, t in settings.items()}, copies)
    project.connect()
    tables = Tables(project, settings)
    finder = Finder(project, tables, settings)
    finder.find()
    pages = Pages(project, finder, settings, texts)
    finder.routes += pages.find()
    reader = _Reader(project, finder, tables, pages)
    steps: dict[Place, _Step] = {}

    def follow(places: Iterable[Place]) -> None:
        waiting = deque(places)
        while waiting:
            place = waiting.popleft()
            if place not in steps:
                steps[place] = step = reader.read(place)
                waiting += step.calls

    follow(p for r in finder.routes for p in (r.handler, *(a[0] for a in r.around)) if p)
    kept_routes = []
    for route in finder.routes:
        rest = [reader.rest(*unit) for unit in route.handed]
        if route.inner:
            rest.append(reader.rest(route.handler.path, route.handler.unit, route.handler.start,
                                    route.handler.end))
        follow(to for step in rest for to in step.calls)
        if route.kind == COMMAND and not _touches([route.handler], steps) or rest and not any(
                step.tables or _touches(step.calls, steps) for step in rest):
            continue
        kept_routes.append(route)
    finder.routes = kept_routes
    apart = [r for r in finder.repeated if not any(_covers(reader, place, r) for place in steps)]
    follow(r.handler for r in apart)
    finder.routes += [r for r in apart if _touches([r.handler], steps)]
    routes = []
    for route in finder.routes:
        handed = _handed(route.handler, steps, finder)
        route.around = [a for a in route.around if not a[0].before or (
            step := steps[a[0]]).tables or any(to not in handed for to in step.calls)]
    # Steps that no start leads to any more are left out; the same lines
    # doing the same are one step.
    number, kept = {}, []
    same: dict[tuple, int] = {}
    waiting = deque(p for r in finder.routes for p in (r.handler, *(a[0] for a in r.around)) if p)
    while waiting:
        place = waiting.popleft()
        if place in number:
            continue
        step = steps[place]
        key = place.path, place.unit, place.start, place.end, place.before, place.asked is None, \
            tuple(sorted(step.calls.items(), key=str)), tuple(step.tables), tuple(step.sql)
        if key not in same:
            same[key] = len(kept)
            kept.append(place)
        number[place] = same[key]
        waiting += step.calls
    sent, asked = _sent(project, finder, pages, reader, steps, number)
    used = {name for place in kept for name, _, _ in steps[place].tables}
    for route in finder.routes:
        routes.append({
            "method": route.method, "url": route.url, "framework": route.framework, "kind": route.kind,
            "trigger": route.trigger, "path": route.path, "line": route.line,
            "handler": number.get(route.handler),
            "around": [{"to": number[p], "line": line, "path": path, "way": way}
                       for p, line, path, way in dict.fromkeys(route.around)],
            "unknown": [*route.unknown, *([] if route.handler else ["没有找到处理它的函数"])]})
    return {
        "routes": routes,
        "steps": [_shape(project, finder, place, steps[place], number, texts) for place in kept],
        "tables": {name: tables.known.get(name) or tables.known.get(name.rpartition(".")[2])
                   or Table(name) for name in sorted(used)},
        "unclear": sorted(finder.unclear), "sent": sent, "asked": asked}


def _sent(project: TsProject, finder: Finder, pages: Pages, reader: _Reader, steps: dict[Place, _Step],
          number: dict[Place, int]) -> tuple[dict[int, list[dict]], dict[str, set[str]]]:
    """The requests of what pages lead to, by step, and the addresses in
    each file, also where a function leaves a part to its callers."""
    waiting = [p for r in finder.routes if r.kind == PAGE for p in (r.handler, *(a[0] for a in r.around)) if p]
    if not waiting:
        return {}, {}
    requests = Requests(project, finder)
    seen, found, asked = set(waiting), {}, {}
    for place in waiting:
        new = [to for to in steps[place].calls if to not in seen]
        seen.update(new)
        waiting += new
        if place not in number or number[place] in found:
            continue
        own = found[number[place]] = []
        for unit in reader.units(place.path, place.unit):
            asked.setdefault(place.path, set()).update(
                "".join(p if isinstance(p, str) else HOLE for p in url)
                for one in requests.of((place.path, unit)) for url in one.urls)
            for one in requests.sent((place.path, unit)):
                if place.asked is None or place.start <= one.line <= place.end:
                    own.append({"line": one.line, "methods": list(one.methods), "urls": list(one.urls),
                                "event": pages.event(place.path, unit) or ""})
    return {at: own for at, own in found.items() if own}, asked


def _covers(reader: _Reader, place: Place, route: TsRoute) -> bool:
    """Whether a step has the line that starts something."""
    if place.path != route.path or place.asked is not None and not place.start <= route.line <= place.end:
        return False
    units = reader.project.modules[place.path].units
    return any(units[u]["line"] <= route.line <= units[u]["end"] and any(
        line == route.line and called == "setInterval" for _, line, _, called in units[u]["uses"])
        for u in reader.units(place.path, place.unit))


def _touches(starts: Iterable[Place], steps: dict[Place, _Step]) -> bool:
    waiting = list(starts)
    seen = set(waiting)
    for place in waiting:
        if steps[place].tables:
            return True
        new = set(steps[place].calls) - seen
        seen |= new
        waiting += new
    return False


def _handed(handler: Place | None, steps: dict[Place, _Step], finder: Finder) -> set[Place]:
    """Functions on the way down to the lines that answer."""
    found, waiting = set(), [handler] if handler else []
    while waiting:
        at = waiting.pop()
        for path, unit, _ in finder.callers.get((at.path, finder.home(at.path, at.unit)), ()):
            place = Place(path, finder.home(path, unit))
            if place not in found:
                found.add(place)
                waiting.append(place)
    return found | ({Place(handler.path, finder.home(handler.path, handler.unit))} if handler else set())


def _shape(project: TsProject, finder: Finder, place: Place, step: _Step, number: dict[Place, int],
           texts: dict[str, list[str]]) -> dict:
    unit = project.unit((place.path, place.unit))
    start, end = unit["line"], unit["end"]
    if place.asked is not None:
        start, end = max(start, place.start), min(end, place.end)
    lines = texts.get(place.path, [])
    return {
        "name": finder.name(place.path, place.unit), "path": place.path, "line": start, "end": max(start, end),
        "code": "\n".join(lines[start - 1:end]),
        "calls": [{"to": number[to], "line": line, "way": way} | (
            {"event": step.events[to]} if to in step.events else {}) for to, (line, way) in
                  sorted(step.calls.items(), key=lambda item: item[1][0])],
        "tables": [{"line": min(at), "how": how, "table": table, "by": by}
                   | ({"lines": sorted(at)} if len(at) > 1 else {})
                   for (table, how, by), at in sorted(step.tables.items(), key=lambda i: min(i[1]))],
        "sql": [{"line": line, "text": text} for line, text in sorted(step.sql)],
        "unknown": [{"line": line, "what": what, "common": common}
                    for line, what, common in sorted(step.unknown)]}
