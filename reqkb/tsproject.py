"""What names in JavaScript and TypeScript lead to, across the files of a project.

Modules are found as the compiler and bundlers do: relative paths,
``paths`` of tsconfig.json, and packages of the same repository. What a
name stands for follows from imports, declared types, what variables are
given and what functions return. Nothing is run.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from typing import NamedTuple

from .testlinks import Key, Link
from .tsread import TsModule
from .words import is_test_path

_MAX_DEPTH = 40
_MAX_SPREAD = 20
_MAX_CALLS = 200  # that give a parameter something
_MAX_GIVEN = 8  # different things a parameter is given, to tell anything
_ENDINGS = (".ts", ".tsx", ".mts", ".cts", ".d.ts", ".js", ".jsx", ".mjs", ".cjs", ".vue")
_WRITTEN = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
_GLOBAL = {":window", ":globalThis", ":self"}
_PLATFORM = {"fetch", "XMLHttpRequest", "EventSource", "WebSocket", "navigator", "location", "document", "console"}
_BUILT = {"dist", "lib", "build", "out", "output", "es", "esm", "cjs"}
_ONE_OF = {"find", "findLast", "at", "pop", "shift", "get"}
_SOME_OF = {"filter", "slice", "concat", "reverse", "sort", "toSorted", "values", "splice"}
# What gives back the function it is given, more or less.
_SAME_FUNCTION = {"useCallback", "useEvent", "useEffectEvent", "useMemoizedFn", "useEventCallback", "debounce",
                  "throttle", "useDebouncedCallback", "useThrottleFn", "useDebounceFn", "memo", "forwardRef",
                  "observer"}
# Methods of a list that call what they are given with its elements.
EACH = {"map", "forEach", "some", "every", "filter", "find", "findIndex", "findLast", "flatMap"}
CONFIG_RE = re.compile(r"(?:^|/)(?:package|[tj]sconfig[\w.-]*|vercel)\.json$|(?:^|/)wrangler\.[\w.]+$|"
                       r"\.prisma$|\.html?$")
_JSONC_RE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/|,(?=\s*(?:/\*.*?\*/\s*|//[^\n]*\n\s*)*[}\]])',
                       re.S)


class Value(NamedTuple):
    """What an expression may be.

    ``def``: a definition itself; ``inst``: something made of a class or
    fitting an interface; ``obj``: a written object, or a type listing
    members; ``fn``: a function without a name (its unit); ``mod``: a
    whole file; ``list``: several of what a node says; ``ft``: a function
    known by its type; ``ext``: from outside, by its dotted ``name``.
    """

    kind: str
    path: str = ""
    index: int = -1
    name: str = ""

    @property
    def key(self) -> Key:
        return self.path, self.index


def read_config(text: str) -> dict:
    """JSON that may have comments and commas too many."""
    try:
        found = json.loads(_JSONC_RE.sub(lambda m: m[1] or "", text.lstrip("\ufeff")))
    except (ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


class Places:
    """Which file of the repository a module name means."""

    def __init__(self, paths: set[str], configs: dict[str, dict]) -> None:
        self.paths, self.configs = paths, configs
        self.packages: dict[str, str] = {}  # name -> directory
        self.homes: set[str] = set()  # directories with a package.json
        self.settings: dict[str, list[str]] = defaultdict(list)  # directory -> tsconfig files
        for path, config in sorted(configs.items()):
            home, _, name = path.rpartition("/")
            if not CONFIG_RE.search(path) or name.startswith(("wrangler.", "vercel.")) \
                    or name.endswith(".prisma"):
                continue  # not about modules, or only there as another one extends it
            if name == "package.json":
                self.homes.add(home)
                if isinstance(config.get("name"), str):
                    self.packages.setdefault(config["name"], home)
            else:
                self.settings[home].append(path)
        self._aliases: dict[str, list[tuple[str, list[str]]]] = {}
        self._known: dict[tuple[str, str], str | None] = {}

    def find(self, module: str, path: str) -> str | None:
        """The file ``module`` means in ``path``; None for one outside."""
        home = path.rpartition("/")[0]
        key = home, module
        if key not in self._known:
            self._known[key] = self._find(module.partition("?")[0], home)
        return self._known[key]

    def _find(self, module: str, home: str) -> str | None:
        if module.startswith("."):
            return self.at(_joined(home, module))
        for prefix, targets in self.aliases(home):
            start, star, end = prefix.partition("*")
            if module == prefix or star and module.startswith(start) and module.endswith(end) \
                    and len(module) >= len(start) + len(end):
                middle = module[len(start):len(module) - len(end)] if star else ""
                for target in targets:
                    if found := self.at(target.replace("*", middle)):
                        return found
        parts = module.split("/")
        name = "/".join(parts[:2]) if module.startswith("@") else parts[0]
        if name in self.packages:
            return self.package(name, "/".join(parts[len(name.split("/")):]))
        near = self.near(home)
        if module.startswith("#") and near is not None:
            given = self._config(near).get("imports")
            for target in _exported(given if isinstance(given, dict) else {}, module):
                if found := self.at(_joined(near, target)):
                    return found
        # What bundlers are commonly told, where no tsconfig.json says so.
        if near is not None and module.startswith(("@/", "~/")):
            for root in ("src", "app", ""):
                if found := self.at(_joined(near, f"{root}/{module[2:]}")):
                    return found
        return None

    def run(self) -> set[str]:
        """Files the commands and programs of a package.json name."""
        found = set()
        for home in self.homes:
            config = self._config(home)
            words = [w for name in ("scripts", "bin") for part in (config.get(name),) for text in (
                part.values() if isinstance(part, dict) else [part]) if isinstance(text, str)
                for w in re.split(r"[\s;&|\"'=]+", text)]
            found |= {self.at(_joined(home, w)) for w in words if re.search(r"\.[mc]?[jt]sx?$", w)}
        return found - {None}

    def near(self, home: str) -> str | None:
        """The directory of the package a file belongs to."""
        for directory in _upwards(home):
            if directory in self.homes:
                return directory
        return None

    def _config(self, home: str) -> dict:
        return self.configs.get(f"{home}/package.json" if home else "package.json", {})

    def at(self, place: str | None) -> str | None:
        """The file for a path that may lack its ending."""
        if place is None:
            return None
        stem, ending = posixpath.splitext(place)
        tries = [place, *(stem + e for e in _WRITTEN.get(ending, ())),
                 *(place + e for e in _ENDINGS),
                 *((f"{place}/index" if place else "index") + e for e in _ENDINGS)]
        return next((t for t in tries if t in self.paths), None)

    def aliases(self, home: str) -> list[tuple[str, list[str]]]:
        for directory in _upwards(home):
            if files := self.settings.get(directory):
                if directory not in self._aliases:
                    found: list[tuple[str, list[str]]] = []
                    for file in files:
                        found += [a for a in self._paths(file) if a not in found]
                    # The longest prefix is the closest.
                    self._aliases[directory] = sorted(
                        found, key=lambda a: -len(a[0].partition("*")[0]))
                if self._aliases[directory]:
                    return self._aliases[directory]
        return []

    def _paths(self, file: str, depth: int = 0) -> list[tuple[str, list[str]]]:
        config, home = self.configs.get(file, {}), file.rpartition("/")[0]
        options = config.get("compilerOptions")
        options = options if isinstance(options, dict) else {}
        paths = options.get("paths")
        base = self._base(file) if isinstance(paths, dict) or "baseUrl" in options else None
        root = home if base is None else base
        found = [(prefix, [t for target in targets if isinstance(target, str)
                           and (t := _joined(root or "", target)) is not None])
                 for prefix, targets in paths.items() if isinstance(targets, list)] \
            if isinstance(paths, dict) else []
        if base is not None:
            found.append(("*", [f"{root}/*" if root else "*"]))
        for places in self.above(file) if depth <= 5 and not isinstance(paths, dict) else ():
            if place := next((p for p in places if p in self.configs), None):
                found += self._paths(place, depth + 1)
        return found

    def _base(self, file: str, depth: int = 0) -> str | None:
        """The ``baseUrl`` that holds in a file, also from those it extends."""
        options = self.configs.get(file, {}).get("compilerOptions")
        if isinstance(options, dict) and isinstance(base := options.get("baseUrl"), str):
            return _joined(file.rpartition("/")[0], base)
        for places in reversed([*self.above(file)]) if depth <= 5 and file in self.configs else ():
            if (place := next((p for p in places if p in self.configs), None)) \
                    and (base := self._base(place, depth + 1)) is not None:
                return base
        return None

    def above(self, file: str) -> Iterator[list[str]]:
        """Where the settings may be that a tsconfig.json extends."""
        given, home = self.configs[file].get("extends"), file.rpartition("/")[0]
        for other in given if isinstance(given, list) else [given]:
            if not isinstance(other, str):
                continue
            if other.startswith("."):
                target = _joined(home, other)
            else:
                name = "/".join(other.split("/")[:2 if other.startswith("@") else 1])
                if name not in self.packages:
                    continue
                target = _joined(self.packages[name], "." + other[len(name):])
            if target:
                yield [target, f"{target}.json", f"{target}/tsconfig.json"]

    def package(self, name: str, inner: str) -> str | None:
        """A file of another package here. Its settings often name what
        is only there once built; then the source is looked for."""
        home, config = self.packages[name], self._config(self.packages[name])
        targets = []
        given = config.get("exports")
        if isinstance(given, (str, dict)):
            if isinstance(given, str) or not any(k.startswith(".") for k in given):
                given = {".": given}
            targets += _exported(given, f"./{inner}" if inner else ".")
        if not inner:
            targets += [config[k] for k in ("source", "types", "typings", "module", "main")
                        if isinstance(config.get(k), str)]
        # A declaration only says what is there; the code itself comes first.
        for target in sorted(targets, key=lambda t: bool(re.search(r"\.d\.[cm]?ts$", t))):
            for place in _sources(target):
                if found := self.at(_joined(home, place)):
                    return found
        for place in ([inner, f"src/{inner}"] if inner else ["src/index", "index", "src/main", "src"]):
            if found := self.at(_joined(home, place)):
                return found
        return None


def _upwards(home: str) -> Iterator[str]:
    while True:
        yield home
        if not home:
            return
        home = home.rpartition("/")[0]


def _joined(home: str, place: str) -> str | None:
    """A path below the repository's root, or None."""
    path = posixpath.normpath(posixpath.join(home, place))
    return None if path.startswith(("..", "/")) else "" if path == "." else path


def _exported(given: dict, wanted: str) -> list[str]:
    """What ``exports`` or ``imports`` of package.json say for a name."""

    def leaves(entry) -> list[str]:
        if isinstance(entry, str):
            return [entry]
        if isinstance(entry, dict):
            entry = list(entry.values())
        return [leaf for part in entry for leaf in leaves(part)] if isinstance(entry, list) else []

    if wanted in given:
        return leaves(given[wanted])
    for key, entry in given.items():
        start, star, end = key.partition("*")
        if star and wanted.startswith(start) and wanted.endswith(end) \
                and len(wanted) >= len(start) + len(end):
            middle = wanted[len(start):len(wanted) - len(end)]
            return [leaf.replace("*", middle) for leaf in leaves(entry)]
    return []


def _sources(target: str) -> list[str]:
    """./dist/index.js, and where that was built from."""
    stem = re.sub(r"\.(?:d\.[mc]?ts|[mc]?js|jsx)$", "", target)
    parts = [p for p in stem.split("/") if p != "."]
    inner = [p for p in parts if p not in _BUILT]
    return [target, "/".join(parts), "/".join(["src", *inner]), "/".join(inner) or "index"]


class TsProject:
    def __init__(self, modules: dict[str, TsModule], configs: dict[str, dict],
                 copies: dict[str, str] | None = None) -> None:
        """``copies`` are files left out as another says the same."""
        self.modules, self.copies = modules, copies or {}
        self.places = Places({*modules, *self.copies}, configs)
        self._values: dict[tuple, frozenset[Value]] = {}
        self._named: dict[tuple[str, int], frozenset[Key]] = {}
        self._origins: dict[tuple[str, int, bool], list[tuple[str, int]]] = {}
        self._busy: set[tuple] = set()
        self._empty: set[tuple] = set()
        self._depth = 0
        # Only filled by ``connect``: what parameters are given by the
        # calls of a function, and what fits an interface or listed type.
        self.given: dict[tuple[str, int], list[tuple[str, int]]] = {}
        self.fitting: dict[Value, list[Value]] = {}
        self.globals: dict[tuple[str | None, str], list[tuple[str, int]]] = defaultdict(list)
        for path, module in modules.items():
            # Tests put stand-ins there.
            for name, number in () if _is_test(path) else module.globals.items():
                if name in _PLATFORM:  # put around what is there, for a while
                    continue
                self.globals[self._package(path), name].append((path, number))

    def _package(self, path: str) -> str | None:
        return self.places.near(path.rpartition("/")[0])

    def global_(self, path: str, name: str) -> tuple[str, int] | None:
        """What a name that nothing in the file declares means."""
        found = self.globals.get((self._package(path), name), ())
        return found[0] if len(found) == 1 else None

    def shared(self, value: Value, name: str) -> tuple[str, int] | None:
        """What a file here has put on ``window`` under a name."""
        return self.global_(value.path, name) if value.name in _GLOBAL and value.path else None

    # --- modules

    def file(self, module: str, path: str) -> str | None:
        found = self.places.find(module, path)
        return self.copies.get(found, found) if found else None

    def imports(self) -> Iterator[tuple[str, str, str, bool, bool]]:
        """Importing file, imported file, name or "", whether only for its
        types: then the compiler takes the import away, and whether it
        loads the file even if nothing here uses the name."""
        for path, module in self.modules.items():
            for source, names, _, only_types, loads in module.imports:
                if (target := self.file(source, path)) and target != path:
                    for name in names:
                        erased = only_types or self._is_type(target, name)
                        yield path, target, name, erased, loads and not erased

    def _is_type(self, path: str, name: str) -> bool:
        found = self.exported(path, name)
        keys = self.named(*found) if found else ()
        return bool(keys) and all(self.definition(k)["type"] in ("interface", "type") for k in keys)

    def exported(self, path: str, name: str) -> tuple[str, int] | None:
        """The node for an exported name, and the file it is in."""
        waiting, seen = [path], set()
        while waiting:
            at = waiting.pop(0)
            if at in seen or at not in self.modules:
                continue
            seen.add(at)
            module = self.modules[at]
            if name in module.exports:
                return at, module.exports[name]
            if name == "default" and "=" in module.exports:
                return at, module.exports["="]
            waiting += [target for star in module.stars if (target := self.file(star, at))]
        return None

    # --- values

    def node(self, path: str, number: int) -> list:
        return self.modules[path].nodes[number]

    def definition(self, key: Key) -> dict:
        return self.modules[key[0]].definitions[key[1]]

    def unit(self, key: Key) -> dict:
        return self.modules[key[0]].units[key[1]]

    def eval(self, path: str, number: int) -> frozenset[Value]:
        """Everything a node may stand for, as far as it can be told."""
        node = self.node(path, number)
        # All the places naming a variable or an import get one answer.
        key = path, ~node[1] if node[0] == "v" else tuple(node) if node[0] == "i" else number
        if key in self._values:
            return self._values[key]
        if key in self._busy or key in self._empty or self._depth > _MAX_DEPTH:
            return frozenset()
        self._busy.add(key)
        self._depth += 1
        try:
            found = frozenset(self._eval(path, node, number))
        finally:
            self._busy.discard(key)
            self._depth -= 1
        # Nothing may only mean that it was too deep, or on the way here:
        # that is not asked again until the question it came from is done.
        if found or not self._busy:
            self._values[key] = found
        else:
            self._empty.add(key)
        if not self._busy:
            if not found:  # nor did anything on the way lead anywhere
                self._values.update(dict.fromkeys(self._empty, found))
            self._empty.clear()
        return found

    def _eval(self, path: str, node: list, number: int) -> Iterator[Value]:
        kind = node[0]
        if kind == "v":
            _, values, type_, _ = self.modules[path].variables[node[1]]
            known = self.typed(self.eval(path, type_) if type_ is not None else (),
                               [(path, value) for value in values])
            if (given := self.given.get((path, node[1]))) and len(given) <= _MAX_CALLS:
                found = {v for at in given for v in self.eval(*at)}
                if len(found) <= _MAX_GIVEN and not any(v.kind == "inst" and self.definition(
                        v.key)["type"] == "class" for v in known):
                    yield from found
            if known:
                yield from known
            else:
                for value in values:
                    yield from self.eval(path, value)
        elif kind == "d":
            made = self.definition((path, node[1]))
            if made["type"] == "constant":
                known = self.typed(self.eval(path, made["is"]) if "is" in made else (),
                                   [(path, made["value"])] if "value" in made else [])
                yield from known or (self.eval(path, made["value"]) if "value" in made else ())
            else:
                yield Value("def", path, node[1])
        elif kind == "f":
            yield Value("fn", path, node[1])
        elif kind == "i":
            yield from self._imported(path, node[1], node[2])
        elif kind == "g":
            if found := self.global_(path, node[1]):
                yield from self.eval(*found)
            else:
                yield Value("ext", path, number, f":{node[1]}")
        elif kind == ".":
            for value in self.eval(path, node[1]):
                yield from self.member(value, node[2])
        elif kind == "x":
            index = self.node(path, node[2])
            for value in self.eval(path, node[1]):
                if index[0] == "s":
                    yield from self.member(value, index[1])
                else:
                    yield from self.element(value, index[1] if index[0] == "n" else None)
        elif kind == "c":
            yield from self._called(path, node, number)
        elif kind == "new":
            for value in self.eval(path, node[1]):
                if value.kind == "def" and self.definition(value.key)["type"] in ("class", "function"):
                    yield value._replace(kind="inst")
                elif value.kind == "ext":
                    yield Value("ext", path, number, value.name + "()")
        elif kind == "o":
            yield Value("obj", path, number)
        elif kind in ("a", "list"):
            yield Value("list", path, number)
        elif kind == "?":
            for part in node[1]:
                yield from self.eval(path, part)
        elif kind == "&&":
            yield from self.eval(path, node[2])
        elif kind == "||":
            yield from self.eval(path, node[1])
            yield from self.eval(path, node[2])
        elif kind == "this" and node[1] >= 0:
            yield Value("inst", path, node[1])
        elif kind == "super" and node[1] >= 0:
            for base in self.definition((path, node[1])).get("bases", ()):
                for value in self.eval(path, base):
                    yield value._replace(kind="inst") if value.kind == "def" else value
        elif kind == "...":
            for value in self.eval(path, node[1]):
                yield from self.element(value, None)
        elif kind == "of":
            for value in self.eval(path, node[1]):
                if value.kind == "def":
                    made = self.definition(value.key)
                    if made["type"] == "type":
                        yield from self.eval(value.path, made["value"])
                    elif made["type"] in ("class", "interface"):
                        yield value._replace(kind="inst")
                elif value.kind == "ext":
                    yield Value("ext", path, number, value.name + "()")
        elif kind == "ft":
            yield Value("ft", path, number)

    def _imported(self, path: str, module: str, name: str) -> Iterator[Value]:
        target = self.file(module, path)
        if target is None:
            # Also a relative path to what a tool writes and Git ignores.
            yield Value("ext", path, -1, module if name == "*" else f"{module}.{name}")
        elif name == "*":
            if (whole := self.modules[target].exports.get("=")) is not None:
                yield from self.eval(target, whole)
            else:
                yield Value("mod", target)
        elif found := self.exported(target, name):
            yield from self.eval(*found)
        elif (whole := self.modules[target].exports.get("=")) is not None:
            for value in self.eval(target, whole):
                yield from self.member(value, name)

    def _called(self, path: str, node: list, number: int) -> Iterator[Value]:
        for value in self.eval(path, node[1]):
            if value.kind == "ext":
                last = value.name.rpartition(".")[2]
                if value.name == ":Object.assign":
                    for given in node[2]:
                        yield from self.eval(path, given)
                elif value.name in (":Object.freeze", ":structuredClone") and node[2]:
                    yield from self.eval(path, node[2][0])
                elif last in _SAME_FUNCTION and node[2]:
                    yield from self.eval(path, node[2][0])
                elif last == "inject" and node[2] and (made := [
                        v for v in self.eval(path, node[2][0]) if v.kind == "def"]):
                    yield from (v._replace(kind="inst") for v in made)
                else:
                    yield Value("ext", path, number, value.name + "()")
            elif value.kind == "of list":
                whole = value._replace(kind="list", name="")
                if value.name in _ONE_OF:
                    yield from self.element(whole, None)
                elif value.name in _SOME_OF:
                    yield whole
                elif value.name == "flatMap" and node[2]:
                    for each in self.eval(path, node[2][0]):
                        yield from self.returned(each)
            else:
                yield from self.returned(value)

    def returned(self, value: Value) -> frozenset[Value]:
        """What calling something gives."""
        if value.kind == "ft":
            return self.eval(value.path, self.node(value.path, value.index)[1])
        unit = self.unit_of(value)
        if unit is None or unit["kind"] != "function":
            return frozenset()
        found = self.typed(self.eval(value.path, unit["gives"]) if unit["gives"] is not None else frozenset(),
                           [(value.path, r) for r in unit["returns"]])
        return found or frozenset(v for r in unit["returns"] for v in self.eval(value.path, r))

    def typed(self, known, written: list[tuple[str, int]]):
        """What a declared type says. Of a function it only says what that
        returns: then also the functions that are written there."""
        if not known or any(v.kind != "ft" for v in known):
            return known
        return frozenset(known) | {v for at in written for v in self.eval(*at) if self.unit_of(v)}

    def unit_of(self, value: Value) -> dict | None:
        if value.kind == "fn":
            return self.unit(value.key)
        if value.kind == "def" and (unit := self.definition(value.key)["unit"]) is not None:
            return self.unit((value.path, unit))
        return None

    def origins(self, path: str, number: int, given: bool = False) -> list[tuple[str, int]]:
        """Where a value is written out: what a variable, a constant, an
        import or a property was given, and with ``given`` a parameter."""
        key = path, number, given
        if key not in self._origins:
            found, seen, waiting = [], {(path, number)}, [(path, number)]
            for at in waiting:
                further = self._origin(*at, given)
                if further is None or len(waiting) > 200:
                    found.append(at)
                    continue
                new = [one for one in dict.fromkeys(further) if one not in seen]
                seen.update(new)
                waiting += new
            self._origins[key] = found or [(path, number)]
        return self._origins[key]

    def _origin(self, path: str, number: int, given: bool) -> list[tuple[str, int]] | None:
        """One step of ``origins``; None at the end of the way."""
        node = self.node(path, number)
        kind = node[0]
        if kind == "v":
            _, values, _, is_given = self.modules[path].variables[node[1]]
            found = [(path, value) for value in values]
            if given and is_given:
                found += self.given.get((path, node[1]), ())
            return found if len(found) <= 4 * _MAX_GIVEN else None
        if kind == "d":
            made = self.definition((path, node[1]))
            return [(path, made["value"])] if made["type"] == "constant" and "value" in made else None
        if kind == "i":
            target = self.file(node[1], path) if node[2] != "*" else None
            return [at] if target and (at := self.exported(target, node[2])) else None
        if kind in ("?", "||"):
            return [(path, part) for part in (node[1] if kind == "?" else node[1:])]
        if kind == "...":
            return [(at, part) for at, n in self.origins(path, node[1], given)
                    if (listed := self.node(at, n))[0] == "a" for part in listed[1]] or None
        if kind not in (".", "x"):
            return None
        name = node[2]
        if kind == "x":
            index = self.node(path, name)
            if index[0] != "s":
                return None
            name = index[1]
        found = []
        for value in self.eval(path, node[1]):
            if value.kind == "obj":
                found += self.properties(value, name)
            elif value.kind == "mod":
                found += [at] if (at := self.exported(value.path, name)) else []
            elif value.kind == "ext":
                found += [at] if (at := self.shared(value, name)) else []
            elif value.kind in ("def", "inst"):
                for owner in self.line(value.key):
                    if name in (fields := self.definition(owner).get("fields", {})):
                        found += [(owner[0], n) for n in fields[name]]
                        break
        return found or None

    def element(self, value: Value, at: int | None) -> Iterator[Value]:
        if value.kind == "ext":
            yield value._replace(name=value.name + "[]")
        elif value.kind == "list":
            node = self.node(value.path, value.index)
            if node[0] == "list":
                yield from self.eval(value.path, node[1])
            else:
                for part in node[1] if at is None else node[1][at:at + 1]:
                    yield from self.eval(value.path, part)

    def member(self, value: Value, name: str, seen: set[Value] | None = None) -> Iterator[Value]:
        """``value.name``; ``seen`` are those asked already, as two
        objects may each stand behind the other."""
        seen = {value} if seen is None else seen
        if value.kind == "ext":
            if found := self.shared(value, name):
                yield from self.eval(*found)
            else:
                yield value._replace(name=f"{value.name}.{name}")
        elif value.kind == "mod":
            if found := self.exported(value.path, name):
                yield from self.eval(*found)
        elif value.kind == "list":
            yield value._replace(kind="of list", name=name)
        elif value.kind == "obj":
            for path, number in self.properties(value, name):
                yield from self.eval(path, number)
            for other in self.behind(value):
                if other not in seen:
                    seen.add(other)
                    yield from self.member(other, name, seen)
        elif value.kind in ("inst", "def"):
            for owner in self.line(value.key):
                made = self.definition(owner)
                method = made.get("members", {}).get(name)
                if method is not None:
                    found = Value("def", owner[0], method)
                    if self.definition(found.key).get("get"):
                        yield from self.returned(found)
                    else:
                        yield found
                    return
                if name in (fields := made.get("fields", {})):
                    # The declared type comes first and settles it.
                    for at, number in enumerate(fields[name]):
                        if found := self.typed(self.eval(owner[0], number),
                                               [(owner[0], n) for n in fields[name][at + 1:]]):
                            yield from found
                            break
                    break
            for other in self.behind(value):
                if other not in seen:
                    seen.add(other)
                    yield from self.member(other, name, seen)

    def connect(self) -> None:
        """Follows calls backwards as well: what a function is given, and
        which objects and classes stand behind an interface. What tests
        put in their place does not count."""
        files = [path for path in self.modules if not _is_test(path)]
        calls = [(path, number) for path in files for unit in self.modules[path].units
                 for number, _, via, _ in unit["uses"]
                 if self.node(path, number)[0] in ("c", "new", "j")]
        for _ in range(3):  # what is handed on needs another look
            given: dict[tuple[str, int], list[tuple[str, int]]] = defaultdict(list)
            for path, number in calls:
                node = self.node(path, number)
                if node[0] == "c" and node[2] and self.node(path, node[1])[0] == "." \
                        and self.node(path, node[1])[2] in EACH:
                    self._each(path, node, given)
                if node[0] == "j":
                    parts = [self._properties_of(path, number)]
                else:
                    parts = node[2]
                for value in self.eval(path, node[1]) if parts else ():
                    if value.kind == "def" and self.definition(value.key)["type"] == "class":
                        value = next((v for v in self.member(value, "constructor")), value)
                    unit = self.unit_of(value)
                    for variable, part in zip(unit["params"], parts) if unit else ():
                        at = path, part
                        if at not in given[value.path, variable]:
                            given[value.path, variable].append(at)
            fitting: dict[Value, list[Value]] = defaultdict(list)

            def fits(wanted: frozenset[Value], found: frozenset[Value]) -> None:
                for one in wanted:
                    if one.kind == "inst" and self.definition(one.key)["type"] == "interface" \
                            or one.kind == "obj":
                        fitting[one] += [v for v in sorted(found - wanted) if v not in fitting[one]
                                         and (v.kind == "obj" or v.kind == "inst" and self.definition(
                                             v.key)["type"] == "class")]

            for path in files:
                module = self.modules[path]
                for number, made in enumerate(module.definitions):
                    for promised in made.get("promised", ()):
                        fits(self.eval(path, promised), frozenset([Value("inst", path, number)]))
                    if "is" in made and "value" in made:
                        fits(self.eval(path, made["is"]), self.eval(path, made["value"]))
                for unit in module.units:
                    if unit["gives"] is not None:
                        for back in unit["returns"]:
                            fits(self.eval(path, unit["gives"]), self.eval(path, back))
                for number, (_, values, type_, _) in enumerate(module.variables):
                    if type_ is not None:
                        for at in [*((path, v) for v in values), *given.get((path, number), ())]:
                            fits(self.eval(path, type_), self.eval(*at))
            same = given == self.given and fitting == self.fitting
            self.given, self.fitting = dict(given), dict(fitting)
            self._values.clear()
            self._named.clear()
            self._origins.clear()
            if same:
                break

    def _each(self, path: str, node: list, given: dict) -> None:
        """Of ``list.map(one => ...)``, what ``one`` may be."""
        for whole in self.eval(path, self.node(path, node[1])[1]):
            listed = self.node(whole.path, whole.index) if whole.kind == "list" else [None]
            parts = listed[1] if listed[0] == "a" else [listed[1]] if listed[0] == "list" else []
            for value in self.eval(path, node[2][0]):
                unit = self.unit_of(value)
                if unit and unit["params"]:
                    given[value.path, unit["params"][0]] += [
                        at for part in parts if (at := (whole.path, part))
                        not in given[value.path, unit["params"][0]]]

    def _properties_of(self, path: str, number: int) -> int:
        """What a component is given, as an object."""
        nodes = self.modules[path].nodes
        if len(nodes[number]) == 4:
            nodes.append(["o", nodes[number][2], []])
            nodes[number].append(len(nodes) - 1)
        return nodes[number][4]

    def properties(self, value: Value, name: str) -> list[tuple[str, int]]:
        """The nodes given to a name in a written object."""
        found, waiting = [], [value]
        for one in waiting:
            node = self.node(one.path, one.index)
            if name in node[1]:
                found.append((one.path, node[1][name]))
            elif len(waiting) <= _MAX_SPREAD:
                waiting += [other for spread in node[2] for other in self.eval(one.path, spread)
                            if other.kind == "obj" and other not in waiting]
        return found

    def behind(self, value: Value) -> list[Value]:
        """What stands behind an interface, unless it could be anything."""
        found = self.fitting.get(value, ())
        return found if len(found) <= _MAX_GIVEN else []

    def line(self, key: Key) -> list[Key]:
        """A class or interface and those it builds on."""
        found, waiting = [], [key]
        while waiting:
            at = waiting.pop(0)
            if at in found or len(found) > 20:
                continue
            found.append(at)
            for base in self.definition(at).get("bases", ()):
                waiting += [v.key for v in self.eval(at[0], base) if v.kind in ("def", "inst")]
        return found

    # --- definitions by name

    def named(self, path: str, number: int) -> frozenset[Key]:
        """The definitions a node names, or the nearest one it goes
        through: of ``Color.Red`` the enumeration."""
        key = path, number
        if key in self._named:
            return self._named[key]
        mark = "named", key
        if mark in self._busy or self._depth > _MAX_DEPTH:
            return frozenset()
        self._busy.add(mark)
        self._depth += 1
        try:
            found = frozenset(self._names(path, self.node(path, number), number))
        finally:
            self._busy.discard(mark)
            self._depth -= 1
        if found or not self._busy:
            self._named[key] = found
        return found

    def through(self, path: str, number: int) -> set[Key]:
        """Constants and classes whose members a node names: of
        ``api.list()``, ``api``."""
        found: set[Key] = set()
        while (node := self.node(path, number))[0] in (".", "c", "new", "x", "j"):
            number = node[1]
            if node[0] in (".", "x"):
                direct = self.node(path, number)[0] in ("d", "i")
                found |= {k for k in self.named(path, number)
                          if self.definition(k)["type"] == "constant"
                          or direct and self.definition(k)["type"] == "class"}
        return found

    def _names(self, path: str, node: list, number: int) -> set[Key]:
        kind = node[0]
        if kind == "d":
            return {(path, node[1])}
        if kind in ("c", "new", "j", "of"):
            return set(self.named(path, node[1]))
        if kind == "g":
            found = self.global_(path, node[1])
            return set(self.named(*found)) if found else set()
        if kind == "i":
            target = self.file(node[1], path)
            if target is None or node[2] == "*":
                return set()
            if found := self.exported(target, node[2]):
                return set(self.named(*found))
            whole = self.modules[target].exports.get("=")
            return set() if whole is None else {
                k for value in self.eval(target, whole) for k in self._part(value, node[2])}
        if kind == "v":
            return {v.key for v in self.eval(path, number) if v.kind == "def"}
        if kind == ".":
            found = {k for value in self.eval(path, node[1]) for k in self._part(value, node[2])}
            return found or set(self.named(path, node[1]))
        if kind == "x":
            return set(self.named(path, node[1]))
        if kind == "super" and node[1] >= 0:
            return {k for base in self.definition((path, node[1])).get("bases", ())
                    for k in self.named(path, base)}
        return set()

    def _part(self, value: Value, name: str) -> set[Key]:
        """The definitions behind ``value.name``."""
        if value.kind in ("mod", "ext"):
            found = self.exported(value.path, name) if value.kind == "mod" else self.shared(value, name)
            return set(self.named(*found)) if found else set()
        if value.kind == "obj":
            # A property that names a function, not one made by calling it
            # or known by its type alone.
            return {k for path, number in self.properties(value, name)
                    if self.node(path, number)[0] in ("d", "i", "v", "g", ".")
                    for k in self.named(path, number)}
        if value.kind in ("inst", "def"):
            for owner in self.line(value.key):
                made = self.definition(owner)
                if (method := made.get("members", {}).get(name)) is not None:
                    return {(owner[0], method)}
                if name in made.get("fields", {}):
                    if made["type"] in ("interface", "enum") or value.kind == "def":
                        return {owner}  # its members have no entry of their own
                    return set()
        return set()


def _is_test(path: str) -> bool:
    return is_test_path(path) or bool(re.search(r"/(?:test|e2e|cypress)/", f"/{path}"))


def link_modules(project: TsProject, scripts: dict[str, int],
                 ) -> tuple[dict[Key, list[Link]], Counter]:
    """Links of every atom and the calls they explain, as ``link_uses``
    of testlinks.py gives for Python. ``scripts`` has the atom for what a
    file does itself."""
    links: dict[Key, list[Link]] = {}
    explained: Counter = Counter()
    for path, module in project.modules.items():
        best: dict[int, dict[Key, Link]] = defaultdict(dict)
        for unit in module.units:
            source = scripts.get(path) if unit["owner"] is None else unit["owner"]
            if source is None:
                continue
            for number, line, via, called in unit["uses"]:
                found = project.named(path, number)
                if called and found:
                    explained[path, source, line, called] += 1
                for key in sorted(found | (through := project.through(path, number))):
                    link = Link(key, line, via, len(found)) if key in found - through \
                        else Link(key, line, "reference", 1)
                    old = best[source].get(key)
                    if old is None or (link.candidates, link.via == "reference", line) < (
                            old.candidates, old.via == "reference", old.line):
                        best[source][key] = link
        for source, found in best.items():
            links[path, source] = sorted(found.values(), key=lambda link: link.line)
    return links, explained
