"""Pages of a front end in JavaScript or TypeScript, and what is done on them.

A page is what a router names (Vue Router, React Router, Next.js), an
HTML file with scripts of the project, or a file that starts an app.
Of Vue components the template is looked at for the components in it and
the functions its events call.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator

from .entries import LABELS, PAGE
from .sqltables import HOLE
from .tsproject import TsProject
from .tsroutes import Finder, Place, TsRoute, Unit, _next_url, joined

EVENT, RENDER, CALL, REFERENCE = "event", "render", "call", "reference"
_ROUTE_RE = re.compile(r"(?:react-router(?:-dom)?|wouter|@remix-run/react|preact-router)\.(?:\w+\.)?Route$")
_MOUNT_RE = re.compile(r"(?:react-dom(?:/client)?\.(?:default\.)?(?:createRoot|hydrateRoot)\(\)\.render|"
                       r"react-dom(?:/client)?\.(?:default\.)?(?:render|hydrate|hydrateRoot)|"
                       r"vue\.create(?:SSR)?App|vue\.default)$")
_PAGE_FILE_RE = re.compile(r"(?:^|/)app/(?:(.*)/)?(page|layout)\.[jt]sx?$")
_OLD_PAGE_RE = re.compile(r"(?:^|/)pages/(?!api/)((?:.*/)?(?!_app|_document|_error)[^/]+)\.[jt]sx?$")
_TAG_RE = re.compile(r"""<([A-Za-z][\w.-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>""")
_MARK_RE = re.compile(r"""(?<![\w:@.-])(@|v-on:|:|v-bind:|on)([\w:-]+)(?:\.[\w.-]+)*\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_SCRIPT_RE = re.compile(r"""<script\b[^>]*?\bsrc\s*=\s*["']?([^"'\s>]+)""", re.I)
_IMPORT_RE = re.compile(r"""^\s*import\s+(?:type\s+)?(\w+)\s*(?:,[^'"]*)?from\s*['"]([^'"]+)['"]"""
                        r"""|^\s*(?:const|let|var)\s+(\w+)\s*=\s*\w+\([^'"]*?import\(\s*['"]([^'"]+)['"]""", re.M)
_EVENTS = {"click": "点击", "dblclick": "双击", "doubleclick": "双击", "press": "点击", "submit": "提交",
           "change": "修改", "input": "输入", "confirm": "确认", "ok": "确认", "positiveclick": "确认",
           "select": "选择", "keydown": "按键", "keyup": "按键", "keypress": "按键", "drop": "拖放",
           "valuechange": "修改", "checkedchange": "修改", "update": "修改"}
_LISTENED = {"click", "dblclick", "submit", "change", "input", "keydown", "keyup", "keypress", "drop"}
# What a library runs of the options it is given.
_MOST = 12  # components one element may be
_OPTIONS = {"queryFn", "mutationFn", "fetcher"}


def _event(name: str, text: str = "") -> str:
    """onClick, @click, update:value -> what the visitor does."""
    plain = re.sub(r"[^a-z]", "", re.sub(r"^on(?=[A-Z])", "", name).partition(":")[0].lower())
    return _EVENTS.get(plain, name) + (f"“{text}”" if text else "")


class Pages:
    def __init__(self, project: TsProject, finder: Finder, settings: dict[str, str],
                 texts: dict[str, list[str]]) -> None:
        self.project, self.finder, self.settings, self.lines = project, finder, settings, texts
        self.events: dict[Unit, str] = {}  # functions written where an event is named
        # Mentions of a function that are more than that: way and event.
        self.mentions: dict[tuple[str, int], tuple[str, str]] = {}
        self.routed: set[tuple[str, int]] = set()  # elements that are pages of their own
        self.routes: list[TsRoute] = []
        self._params: dict[str, set[tuple[str, int]]] = {}
        self._templates: dict[str, list[tuple[Unit, int, str, str]]] = {}

    def find(self) -> list[TsRoute]:
        for path in self.finder.files:
            self._handlers_in(path)
        for path in self.finder.files:
            self._written_as_objects(path)
            self._written_as_elements(path)
            self._next(path)
        self._documents()
        return self.routes

    # --- what is done on a page

    def _handlers_in(self, path: str) -> None:
        nodes = self.project.modules[path].nodes
        for node in list(nodes):
            if node[0] == "j":
                for name, value in node[2].items():
                    if re.match(r"on[A-Z]", name):
                        said = next((nodes[node[2][k]][1] for k in ("#text", "title", "label", "aria-label", "text")
                                     if k in node[2] and nodes[node[2][k]][0] == "s" and nodes[node[2][k]][1]), "")
                        self._mark(path, value, EVENT, _event(name, said))
            elif node[0] == "c" and len(node[2]) > 1 and nodes[node[1]][0] == "." \
                    and nodes[node[1]][2] in ("addEventListener", "on") \
                    and nodes[node[2][0]][0] == "s" and (
                        (name := nodes[node[2][0]][1]) in _LISTENED or nodes[node[2][1]][0] == "d"):
                self._mark(path, node[2][-1] if nodes[node[2][-1]][0] in ("f", "d", "v", ".") else node[2][1],
                           *((EVENT, _event(name)) if name in _LISTENED else (CALL, "")))
            elif node[0] == "o":
                for name in _OPTIONS & node[1].keys():
                    self.mentions[path, node[1][name]] = CALL, ""

    def _mark(self, path: str, number: int, way: str, label: str) -> None:
        node = self.project.node(path, number)
        # An element is read twice, once without what is in it.
        if node[0] == "f":
            self.events[path, node[1]] = max(label, self.events.get((path, node[1]), ""), key=len)
        else:
            self.mentions[path, number] = way, max(label, self.mentions.get((path, number), ("", ""))[1], key=len)
            for part in node[2] if node[0] == "c" else ():  # handleSubmit(save)
                self._mark(path, part, way, label)

    def event(self, path: str, unit: int | None) -> str | None:
        """The event some code only runs on."""
        units = self.project.modules[path].units
        while unit is not None:
            if (path, unit) in self.events:
                return self.events[path, unit]
            if units[unit]["def"] is not None:
                return None
            unit = units[unit]["parent"]
        return None

    def named(self, name: str) -> str:
        """The event of a property such as onClick, or nothing."""
        return _event(name, "") if re.match(r"on[A-Z]", name) else ""

    # --- components

    def component(self, path: str, number: int, depth: int = 0) -> list[Unit]:
        """The functions that make up a component. A Vue file stands for
        its component as a whole."""
        found: list[Unit] = []
        for at, n in self.project.origins(path, number) if depth < 8 else ():
            node = self.project.node(at, n)
            kind = node[0]
            if kind == "i":
                found += self._of_module(self.project.file(node[1], at), node[2])
            elif kind == "j":
                found += self.component(at, node[1], depth + 1)
            elif kind == "c":
                called = self.project.node(at, node[1])
                if called[0] == "." and called[2] == "then" and node[2] and (
                        modules := self._loads(at, called[1])):
                    names = [self.project.node(p, u)[2] for f in self.finder.functions(at, node[2][0])
                             for p, u in self._under_default(f)]
                    for module in modules:
                        for name in names or ["default"]:
                            found += self._of_module(module, name)
                    continue
                for part in node[2]:  # lazy(...), memo(...), withRouter(...)
                    found += self.component(at, part, depth + 1)
                if not found:  # componentFor(name)
                    found += [one for f, u in self.finder.functions(at, node[1])
                              for back in self.project.unit((f, u))["returns"]
                              if self.project.node(f, back)[0] != "j" for one in self.component(f, back, depth + 1)]
            elif kind == "x":  # COMPONENTS[name]
                parts = [(p, part) for p, o in self.project.origins(at, node[1])
                         if (base := self.project.node(p, o))[0] == "o" for part in base[1].values()]
                for one in parts if len(parts) <= _MOST else ():
                    found += self.component(*one, depth + 1)
            else:
                for f, u in self.finder.functions(at, n):
                    unit = self.project.unit((f, u))
                    lazy = [one for back in unit["returns"] if self._loads(f, self._base(f, back))
                            for one in self.component(f, back, depth + 1)]
                    found += lazy or [(f, u)]
                for value in self.project.eval(at, n):
                    if value.kind == "def" and self.project.definition(value.key)["type"] == "class":
                        members = self.project.definition(value.key).get("members", {})
                        found += [(value.path, self.project.definition((value.path, members[m]))["unit"])
                                  for m in ("render", "componentDidMount", "componentDidUpdate") if m in members]
        return list(dict.fromkeys(found))

    def _base(self, path: str, number: int) -> int:
        """What ``then`` is called on, if an expression is such a call."""
        node = self.project.node(path, number)
        called = self.project.node(path, node[1]) if node[0] == "c" else ["u"]
        return called[1] if called[0] == "." and called[2] == "then" else number

    def _loads(self, path: str, number: int, depth: int = 0) -> list[str]:
        """The files that import(...) or a function with it loads."""
        node = self.project.node(path, number)
        if node[0] == "i" and node[2] == "*":
            target = self.project.file(node[1], path)
            return [target] if target else []
        if node[0] != "c" or depth > 3:
            return []
        return [target for f, u in self.finder.functions(path, node[1]) for back in self.project.unit((f, u))["returns"]
                for target in self._loads(f, back, depth + 1)]

    def handed_in(self, path: str, number: int) -> bool:
        """Whether a function comes from outside a component or a hook; it
        counts where it is given."""
        for _ in range(12):
            node = self.project.node(path, number)
            if node[0] in (".", "||"):
                number = node[1]
            elif node[0] == "v":
                _, values, _, given = self.project.modules[path].variables[node[1]]
                if given:
                    return (path, node[1]) in self._taken(path)
                if len(values) != 1:
                    return False
                number = values[0]
            else:
                return False
        return False

    def _taken(self, path: str) -> set[tuple[str, int]]:
        """The parameters of the components and hooks of a file."""
        if path not in self._params:
            module = self.project.modules[path]
            self._params[path] = {(path, variable) for unit in module.units if unit["def"] is not None and re.match(
                r"use[A-Z]|[A-Z]", module.definitions[unit["def"]]["name"].rpartition(".")[2])
                                  for variable in unit["params"]}
        return self._params[path]

    def _under_default(self, unit: Unit) -> list[tuple[str, int]]:
        """``m => ({ default: m.Name })``"""
        return [(unit[0], node[1]["default"]) for back in self.project.unit(unit)["returns"]
                if (node := self.project.node(unit[0], back))[0] == "o" and "default" in node[1]
                and self.project.node(unit[0], node[1]["default"])[0] == "."]

    def _of_module(self, target: str | None, name: str) -> list[Unit]:
        if target is None:
            return []
        if target.endswith(".vue"):
            return [(target, 0)]
        at = self.project.exported(target, "default" if name == "*" else name)
        return self.component(*at) if at else []

    def _inside(self, path: str, number: int) -> Iterator[int]:
        """An element and those in it, the outer ones first."""
        waiting = [number]
        for one in waiting:
            node = self.project.node(path, one)
            if node[0] == "j":
                yield one
                if "#children" in node[2]:
                    waiting += self.project.node(path, node[2]["#children"])[1]
            elif node[0] in ("?", "||", "&&"):
                waiting += node[1] if node[0] == "?" else node[1:]

    # --- where pages are named

    def _add(self, url: str, framework: str, path: str, line: int, own: list[Unit],
             around: list[tuple[Unit, str, int]]) -> None:
        if not own:
            return
        route = TsRoute(LABELS[PAGE], url, framework, path, line, Place(*own[-1]), kind=PAGE)
        seen = {own[-1]}
        for unit, at, n in [*((u, path, line) for u in own[:-1]), *around]:
            if unit not in seen:
                seen.add(unit)
                route.around.append((Place(*unit), n, at, RENDER))
        self.routes.append(route)

    def _line(self, path: str, number: int) -> int:
        """Where an expression stands, if one in it has a line."""
        waiting = [number]
        for one in waiting[:200]:
            node = self.project.node(path, one)
            if node[0] in ("j", "c", "new"):
                return node[3]
            if node[0] == "f":
                return self.project.unit((path, node[1]))["line"]
            if node[0] == "o":
                waiting += node[1].values()
        return 0

    def _written_as_objects(self, path: str) -> None:
        """``{ path: "/x", component: X, children: [...] }``"""
        names = ("component", "Component", "element", "lazy")
        nodes = self.project.modules[path].nodes
        if not any(n[0] == "o" and any(k in n[1] for k in names) and ("path" in n[1] or "children" in n[1])
                   for n in nodes):
            return
        inner = {at for n in nodes if n[0] == "o" and "children" in n[1]
                 for at in self.finder._elements(path, n[1]["children"])}
        declared = {(p, d["value"]): d["line"] for p in self.finder.files
                    for d in self.project.modules[p].definitions if "value" in d} if inner else {}
        seen = set()

        def walk(at: tuple[str, int], front: str, around: list, depth: int) -> None:
            f, n = at
            node = self.project.node(f, n)
            if node[0] != "o" or at in seen or depth > 8:
                return
            texts = self.finder.tables.texts(f, node[1]["path"]) if "path" in node[1] else [""]
            url = texts[0] if len(texts) == 1 else HOLE
            url = url if url.startswith("/") else front.rstrip("/") + "/" + url
            given = next((node[1][k] for k in names if k in node[1]), None)
            own = []
            line = self._line(f, n)
            if given is not None:
                parts = list(self._inside(f, given)) or [given]
                self.routed.update((f, p) for p in parts)
                own = [u for p in parts for u in self.component(f, p)]
                line = line or self._line_of_path(f, node, texts)
            children = self.finder._elements(f, node[1]["children"]) if "children" in node[1] else []
            if own and not (children and "redirect" not in node[1] and self._has_index(children)):
                seen.add(at)
                self._add(_shown(url), "路由表", f, line or 1, own, around)
            for child in children:
                walk(child, url, [*((u, f, line or 1) for u in own), *around], depth + 1)

        given = {id(n[2]) for n in nodes if n[0] == "j"}  # the same as an object
        for number, node in enumerate(list(nodes)):
            if node[0] == "o" and id(node[1]) not in given and ("path" in node[1] or "children" in node[1]) \
                    and (path, number) not in inner and (path, number) not in declared \
                    and any(k in node[1] for k in (*names, "children")):
                walk((path, number), "", [], 0)

    def _has_index(self, children: list[tuple[str, int]]) -> bool:
        return any(node[0] == "o" and ("index" in node[1] or "path" in node[1] and self.finder.tables.texts(
            f, node[1]["path"]) == [""]) for f, n in children for node in [self.project.node(f, n)])

    def _line_of_path(self, path: str, node: list, texts: list[str]) -> int:
        """The line a route's path is written on."""
        if len(texts) != 1 or HOLE in texts[0]:
            return 0
        wanted = re.compile(rf"""\bpath["']?\s*:\s*["'`]{re.escape(texts[0])}["'`]""")
        found = [i for i, line in enumerate(self.lines.get(path, ()), 1) if wanted.search(line)]
        return found[0] if len(found) == 1 else 0

    def _written_as_elements(self, path: str) -> None:
        """``<Route path="/x" element={<X />}>``"""
        nodes = self.project.modules[path].nodes
        routes = {n for n, node in enumerate(nodes) if node[0] == "j" and any(
            v.kind == "ext" and _ROUTE_RE.match(v.name) for v in self.project.eval(path, node[1]))}
        if not routes:
            return
        inner: set[int] = set()
        for n in routes:
            children = nodes[nodes[n][2]["#children"]][1] if "#children" in nodes[n][2] else []
            inner |= {c for child in children for c in self._inside(path, child)} & routes

        def walk(n: int, front: str, around: list) -> None:
            node = nodes[n]
            texts = self.finder.tables.texts(path, node[2]["path"]) if "path" in node[2] else [""]
            url = texts[0] if len(texts) == 1 else HOLE
            url = url if url.startswith("/") else front.rstrip("/") + "/" + url
            given = next((node[2][k] for k in ("element", "component", "render", "Component") if k in node[2]), None)
            children = nodes[node[2]["#children"]][1] if "#children" in node[2] else []
            nested = [c for child in children for c in self._inside(path, child) if c in routes]
            parts = [] if given is None else list(self._inside(path, given)) or [given]
            if given is None and not nested:  # <Route path="/x"><X /></Route>
                parts = [c for child in children for c in self._inside(path, child)]
            self.routed.update((path, p) for p in parts)
            own = [u for p in parts for u in self.component(path, p)]
            if "path" in node[2] or "index" in node[2]:
                self._add(_shown(url), "React Router", path, node[3], own, around)
            for c in nested:
                if c not in done:
                    done.add(c)
                    walk(c, url, [*((u, path, node[3]) for u in own), *around])

        done: set[int] = set()
        for n in sorted(routes - inner):
            walk(n, "", [])

    def _next(self, path: str) -> None:
        exports = self.project.modules[path].exports
        if "default" not in exports:
            return
        if (m := _PAGE_FILE_RE.search(path)) and m[2] == "page":
            around, home = [], posixpath.dirname(path)
            while home:
                for end in (".tsx", ".jsx", ".js", ".ts"):
                    if (layout := f"{home}/layout{end}") in self.project.modules \
                            and (at := self.project.exported(layout, "default")):
                        around += [(u, layout, self.project.unit(u)["line"]) for u in self.component(*at)]
                if home.endswith("app"):
                    break
                home = posixpath.dirname(home)
            url = _next_url(m[1] or "")
        elif (m := _OLD_PAGE_RE.search(path)) and self._has_package(path, "next"):
            around, url = [], _next_url(re.sub(r"(?:^|/)index$", "", m[1]))
        else:
            return
        own = self.component(path, exports["default"])
        self._add(url, "Next.js", path, self.project.unit(own[-1])["line"] if own and own[-1][0] == path else 1,
                  own, around)

    def _has_package(self, path: str, name: str) -> bool:
        while path:
            path = posixpath.dirname(path)
            given = self.project.places.configs.get(posixpath.join(path, "package.json"), {})
            if any(name in (given.get(k) or {}) for k in ("dependencies", "devDependencies")):
                return True
        return False

    def _documents(self) -> None:
        """HTML files with scripts, and files starting an app."""
        covered = set()
        for path, text in self.settings.items():
            if not re.search(r"\.html?$", path):
                continue
            home, scripts = posixpath.dirname(path), []
            for m in _SCRIPT_RE.finditer(text):
                src = re.sub(r"[?#].*", "", m[1])
                for base in (home, posixpath.join(home, "public"), posixpath.join(home, "static"),
                             posixpath.dirname(home), ""):
                    target = posixpath.normpath(posixpath.join(base, src.lstrip("/")))
                    if target in self.project.modules and target in self.finder.files:
                        scripts.append((target, text.count("\n", 0, m.start()) + 1))
                        break
            if not scripts:
                continue
            route = TsRoute(LABELS[PAGE], path, "HTML", path, scripts[0][1], Place(scripts[0][0], 0), kind=PAGE)
            seen = {scripts[0][0]}
            for script, line in scripts:
                for other in [script, *self._loaded(script)]:
                    covered.add(other)
                    if other not in seen:
                        seen.add(other)
                        route.around.append((Place(other, 0), line, path, RENDER))
            for name, line, label in _handlers(text, 0):
                for script in seen:
                    for unit in self._called(script, name):
                        route.around.append((Place(*unit), line, path, EVENT))
            self.routes.append(route)
        for path in self.finder.files:
            if path not in covered and (line := self._mounts(path)):
                route = TsRoute(LABELS[PAGE], path, "启动文件", path, line, Place(path, 0), kind=PAGE)
                route.around += [(Place(other, 0), line, path, RENDER) for other in self._loaded(path)]
                self.routes.append(route)

    def _mounts(self, path: str) -> int:
        """The line on which a file starts an app of React or Vue."""
        return next((line for unit in self.project.modules[path].units for number, line, via, _ in unit["uses"]
                     if via == "call" and (node := self.project.node(path, number))[0] in ("c", "new") and node[2]
                     and any(v.kind == "ext" and _MOUNT_RE.match(v.name)
                             for v in self.project.eval(path, node[1]))), 0)

    def _loaded(self, script: str) -> list[str]:
        """Files a script imports, if they do something when loaded."""
        found = [script]
        for path in found:
            for module, _, _, types, _ in self.project.modules[path].imports:
                target = None if types else self.project.file(module, path)
                if target and target not in found and len(found) < 500 and (
                        not target.endswith((".vue", ".tsx", ".jsx")) or self._mounts(target)):
                    found.append(target)
        return [p for p in found[1:] if any(
            via == "call" and self.finder.functions(p, self.project.node(p, number)[1])
            or (p, number) in self.mentions or called == "fetch" or self._mounts(p)
            for number, _, via, called in self._uses(p) if self.project.node(p, number)[0] == "c")]

    def _uses(self, path: str) -> Iterator[list]:
        """What runs when a file is loaded, or on events it listens to."""
        units = self.project.modules[path].units
        for i, unit in enumerate(units):
            at = i
            while units[at]["def"] is None and units[at]["parent"] is not None:
                at = units[at]["parent"]
            if at == 0:
                yield from unit["uses"]

    # --- Vue templates

    def template(self, path: str) -> list[tuple[Unit, int, str, str]]:
        """What the template of a Vue file leads to: line, way, event."""
        if path not in self._templates:
            self._templates[path] = found = []
            text = "\n".join(self.lines.get(path, ()))
            start, end = re.search(r"^<template\b[^>]*>", text, re.M), text.rfind("</template>")
            if start is None or end < start.end():
                return found
            line = text.count("\n", 0, start.end())
            body = re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m[0]), text[start.end():end], flags=re.S)
            known = {name.lower(): module for a, b, c, d in _IMPORT_RE.findall(text)
                     for name, module in [(a or c, b or d)]}
            for m in _TAG_RE.finditer(body):
                if module := known.get(m[1].replace("-", "").lower()):
                    for unit in self._of_module(self.project.file(module, path), "default"):
                        found.append((unit, line + body.count("\n", 0, m.start()) + 1, RENDER, ""))
            for name, at, label in _handlers(body, line):
                for unit in self._called(path, name):
                    found.append((unit, at, EVENT if label else REFERENCE, label))
                    if not label:  # columns = [{ render(row) { ... } }]
                        found += [(inner, at, CALL, "") for inner in self._written_in(unit)]
        return self._templates[path]

    def _written_in(self, unit: Unit) -> list[Unit]:
        """The functions written out in a constant."""
        units = self.project.modules[unit[0]].units
        if units[unit[1]]["kind"] != "value":
            return []
        found = [unit[1]]
        for at in found:
            found += [i for i in range(at + 1, len(units)) if units[i]["parent"] == at]
        return [(unit[0], i) for i in found[1:] if units[i]["def"] is not None]

    def _called(self, path: str, name: str) -> list[Unit]:
        """The function a template or a page means by a name."""
        module = self.project.modules[path]
        if found := [(path, d["unit"]) for d in module.definitions if d.get("unit") is not None and (
                d["name"] == name or d["name"].endswith((f".methods.{name}", f".setup.{name}")))]:
            return found[:1]
        for number, (own, values, _, given) in enumerate(module.variables):
            if own == name and not given:
                for value in values:
                    if units := self.finder.functions(path, value):
                        return units if len(units) == 1 else []
        return []


def _handlers(text: str, line: int) -> Iterator[tuple[str, int, str]]:
    """Functions named in a template or page: line and event; no event if
    one is only passed on."""
    for tag in _TAG_RE.finditer(text):
        said = re.match(r"\s*(?:\{\{[^}]*?['\"]([^'\"]+)['\"][^}]*\}\}|([^<{]+))", text[tag.end():tag.end() + 200])
        words = " ".join((said[1] or said[2]).split())[:40] if said else ""
        for m in _MARK_RE.finditer(tag[2]):
            value = m[3] if m[3] is not None else m[4]
            at = line + text.count("\n", 0, tag.start(2) + m.start()) + 1
            names = [value.strip()] if re.fullmatch(r"\s*[A-Za-z_$][\w$]*\s*", value) else [] if m[1] in (
                ":", "v-bind:") else re.findall(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*(?=\()", value)
            is_event = m[1] in ("@", "v-on:", "on") or bool(re.match(r"on-?[a-zA-Z]", m[2]))
            for name in names:
                yield name, at, _event(m[2].removeprefix("on-"), words) if is_event else ""


def _shown(url: str) -> str:
    """The path of a page as endpoints have theirs."""
    url = re.sub(r"\([^)]*\)\*?", "", url.replace(HOLE, "<dynamic>"))
    return joined(re.sub(r":(\w+)\?", r":\1", url))
