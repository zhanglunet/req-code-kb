"""What names in Java mean: types, what an expression gives, and which
methods a call may run. Works on what javaread.py read; nothing is compiled.

A class of the project goes by its key, "path:Outer.Inner"; any other goes
by its name as imported, so that a name with ":" is always one of ours.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import NamedTuple

from .javaread import JavaModule
from .sqltables import HOLE
from .words import is_test_path


class JType(NamedTuple):
    name: str
    args: tuple = ()  # of JType or None
    dims: int = 0
    exact: bool = False  # this class itself, not one below it
    seen: str = ""  # the class above that it is declared as, which chooses the overload

    @property
    def last(self) -> str:
        return self.name.rpartition(".")[2]

    @property
    def ours(self) -> bool:
        return ":" in self.name


class Target(NamedTuple):
    """A method, as it runs for an object of a certain class."""

    path: str
    method: int
    owner: str  # the class that writes it
    on: JType


SURE, ONE_OF, BELOW = "sure", "one of", "below"  # how a call leads to a target
STRING, BOOLEAN = JType("String"), JType("boolean")
_PLAIN = {"int", "long", "short", "byte", "char", "float", "double", "boolean", "void", "String", "Integer",
          "Long", "Short", "Byte", "Character", "Float", "Double", "Boolean", "BigDecimal", "BigInteger",
          "Date", "LocalDate", "LocalDateTime", "Instant", "UUID", "Number"}
_BOXED = {"Integer": "int", "Long": "long", "Short": "short", "Byte": "byte", "Character": "char",
          "Float": "float", "Double": "double", "Boolean": "boolean"}
_WIDER = {"byte": 1, "short": 2, "char": 2, "int": 3, "long": 4, "float": 5, "double": 6}
_LISTS = {"List", "Collection", "Set", "Iterable", "ArrayList", "LinkedList", "HashSet", "LinkedHashSet",
          "TreeSet", "Queue", "Deque", "Stream", "Optional", "Page", "IPage", "PageInfo", "Slice", "Flux",
          "Mono", "Iterator", "SortedSet", "CompletableFuture", "Future", "ObjectProvider", "Streamable"}
_MAPS = {"Map", "HashMap", "LinkedHashMap", "TreeMap", "ConcurrentHashMap", "ConcurrentMap", "Entry",
         "Map.Entry", "SortedMap", "EnumMap"}
# Methods of other classes that give more of the same, one element, or many.
_SAME = {"stream", "parallelStream", "filter", "sorted", "distinct", "limit", "skip", "peek", "parallel",
         "sequential", "iterator", "or", "subList", "reversed", "takeWhile", "dropWhile", "toList", "toSet",
         "switchIfEmpty", "doOnNext", "cache", "whenComplete", "exceptionally", "descendingIterator"}
_ONE = {"get", "orElse", "orElseThrow", "orElseGet", "next", "remove", "getFirst", "getLast", "poll", "peek",
        "pop", "join", "block", "getIfAvailable", "getObject", "getIfUnique", "one", "element", "first", "last",
        "getBody", "getData", "getResult", "blockFirst", "elementAt", "getNow", "removeFirst", "removeLast"}
_OPTIONAL = {"findFirst", "findAny", "min", "max", "reduce", "oneOpt", "findOne"}
_MANY = {"getContent", "getRecords", "getList", "getRows", "list", "getItems"}
_MAPPED = {"map", "mapToObj", "thenApply", "thenApplyAsync", "convert"}
_FLAT = {"flatMap", "thenCompose", "flatMapMany", "concatMap"}
_BEANS = {"Component", "Service", "Repository", "Controller", "RestController", "Configuration", "Named",
          "Mapper", "DubboService", "ControllerAdvice", "RestControllerAdvice"}
_FUNCTIONS = {"Function": (0,), "Consumer": (0,), "Predicate": (0,), "UnaryOperator": (0,),
              "BiFunction": (0, 1), "BiConsumer": (0, 1), "BiPredicate": (0, 1), "BinaryOperator": (0, 0),
              "ToIntFunction": (0,), "ToLongFunction": (0,), "ToDoubleFunction": (0,)}
_DEPTH = 40


class JavaProject:
    def __init__(self, modules: dict[str, JavaModule]) -> None:
        self.modules = modules
        self.types: dict[str, dict] = {}
        self.paths: dict[str, str] = {}
        self.full: dict[str, list[str]] = defaultdict(list)
        self.in_package: dict[str, set[str]] = defaultdict(set)
        self.home: dict[tuple[str, int], str] = {}  # the class of a method
        for path, module in modules.items():
            self.in_package[module.package].add(path)
            for made in module.types:
                key = f"{path}:{made['name']}"
                self.types[key], self.paths[key] = made, path
                self.full[f"{module.package}.{made['name']}".lstrip(".")].append(key)
                for method in (*made["methods"], *([] if made["start"] is None else [made["start"]])):
                    self.home[path, method] = key
        self.imported: dict[str, dict[str, str]] = {}
        self.statics: dict[str, dict[str, str]] = {}
        self.wide: dict[str, list[tuple[str, bool]]] = {}
        for path, module in modules.items():
            self.imported[path] = {n.rpartition(".")[2]: n for n, static, all_ in module.imports
                                   if not static and not all_}
            self.statics[path] = {n.rpartition(".")[2]: n.rpartition(".")[0] for n, static, all_ in
                                  module.imports if static and not all_}
            self.wide[path] = [(n, static) for n, static, all_ in module.imports if all_]
        self._named: dict[tuple[str, str, str], str] = {}
        self._parents: dict[str, list[JType]] = {}
        self.methods: dict[str, dict[str, list[int]]] = {}
        for key, made in self.types.items():
            by = self.methods[key] = {}
            for number in made["methods"]:
                by.setdefault(self.method(self.paths[key], number)["name"], []).append(number)
        self._beans: dict[str, list[JType]] | None = None
        self._bean_types: set[str] = set()
        self.fields = {key: {f["name"]: f for f in made["fields"]} for key, made in self.types.items()}
        self.names = {name for by in self.methods.values() for name in by}
        self.below: dict[str, list[str]] = defaultdict(list)
        for key in self.types:
            if not is_test_file(self.paths[key]):
                for parent in self.parents(key):
                    if parent.ours:
                        self.below[parent.name].append(key)
        self._evals: dict[tuple, JType | None] = {}
        self._homes: dict[tuple[str, JType], list] = {}
        self._busy: set[tuple] = set()
        self._below_of: dict[Target, list[Target]] = {}
        self._lineages: dict[JType, list[JType]] = {}
        self._concretes: dict[str, list[str]] = {}
        self.element_of = None  # javatables.py: what a method of a mapper or repository gives

    def method(self, path: str, number: int) -> dict:
        return self.modules[path].methods[number]

    def of(self, target: Target) -> dict:
        return self.modules[target.path].methods[target.method]

    def node(self, path: str, number: int) -> list:
        return self.modules[path].nodes[number]

    def qualname(self, path: str, number: int) -> str:
        """As the atom index names it."""
        name = self.method(path, number)["name"]
        owner = self.types[self.home[path, number]]["name"]
        if name == "<fields>":
            return f"{owner} 的字段初始值"
        return f"{owner}.{owner.rpartition('.')[2] if name == '<init>' else name}"

    # --- types --------------------------------------------------------------------

    def _nearest(self, keys: list[str], path: str) -> str:
        """Of classes with one full name, in several modules, the closest."""
        if len(keys) == 1:
            return keys[0]

        def shared(key: str) -> int:
            count = 0
            for a, b in zip(self.paths[key].split("/"), path.split("/")):
                if a != b:
                    break
                count += 1
            return count
        return max(keys, key=shared)

    def named(self, name: str, path: str, around: str = "") -> str:
        """The key of a class, or its name with its package if imported."""
        asked = (name, path, around)
        if asked not in self._named:
            self._named[asked] = self._find_name(name, path, around)
        return self._named[asked]

    def _find_name(self, name: str, path: str, around: str) -> str:
        first, _, rest = name.partition(".")
        inside = around
        while inside:
            for owner in self._above(f"{path}:{inside}"):
                if (key := f"{owner}.{name}") in self.types:
                    return key
            inside = inside.rpartition(".")[0]
        if (key := f"{path}:{name}") in self.types:
            return key
        if full := self.imported[path].get(first):
            full = f"{full}.{rest}" if rest else full
            return self._nearest(self.full[full], path) if full in self.full else full
        package = self.modules[path].package
        for prefix in [package, *(n for n, static in self.wide[path])]:
            if (full := f"{prefix}.{name}".lstrip(".")) in self.full:
                return self._nearest(self.full[full], path)
        if name in self.full:
            return self._nearest(self.full[name], path)
        for full, owner in self.statics[path].items():
            if full == first and (inner := f"{owner}.{name}") in self.full:
                return self._nearest(self.full[inner], path)
        return name

    def _above(self, key: str, seen: tuple = ()) -> Iterator[str]:
        """A class and those over it, going by names alone."""
        if key not in self.types or key in seen or len(seen) > 8:
            return
        yield key
        made, path = self.types[key], self.paths[key]
        for type_ in (*made["extends"], *made["implements"]):
            if type_ and type_[0] != made["name"].rpartition(".")[2]:
                yield from self._above(self.named(type_[0], path, made["around"]), (*seen, key))

    def type_of(self, type_: list | None, path: str, around: str = "", bound: dict | None = None) -> JType | None:
        """A type as written; ``bound`` has what type parameters stand for."""
        if type_ is None or type_[0] == "?":
            return None
        name, args, dims = type_
        if bound is not None and name in bound:
            found = bound[name]
            return found and found._replace(dims=found.dims + dims)
        return JType(self.named(name, path, around), tuple(
            self.type_of(a, path, around, bound) for a in args), dims)

    def parents(self, key: str) -> list[JType]:
        """The classes and interfaces directly over one, in its own terms:
        a type parameter T of it is JType("<T>")."""
        if key not in self._parents:
            made, path = self.types[key], self.paths[key]
            own = {name: JType(f"<{name}>") for name, _ in made["params"]}
            self._parents[key] = [t for given in (*made["extends"], *made["implements"])
                                  if (t := self.type_of(given, path, made["name"], own)) and t.name != key]
        return self._parents[key]

    def bound(self, on: JType) -> dict[str, JType | None]:
        """What the type parameters of a class stand for."""
        made = self.types[on.name]
        found = {}
        for at, (name, limit) in enumerate(made["params"]):
            given = on.args[at] if at < len(on.args) else None
            found[name] = given or self.type_of(
                limit, self.paths[on.name], made["name"], {n: None for n, _ in made["params"]})
        return found

    @staticmethod
    def filled(type_: JType | None, bound: dict[str, JType | None]) -> JType | None:
        if type_ is None:
            return None
        if type_.name.startswith("<"):
            found = bound.get(type_.name[1:-1])
            return found and found._replace(dims=found.dims + type_.dims)
        return type_._replace(args=tuple(JavaProject.filled(a, bound) for a in type_.args)) if type_.args else type_

    def lineage(self, on: JType) -> list[JType]:
        """A class with all above it, classes before interfaces, those of
        other projects included, each with its type arguments."""
        if on in self._lineages:
            return self._lineages[on]
        found: dict[str, JType] = {}
        waiting = [on]
        later: list[JType] = []
        while waiting or later:
            one = waiting.pop(0) if waiting else later.pop(0)
            if one.name in found:
                continue
            found[one.name] = one
            if not one.ours:
                continue
            bound = self.bound(one)
            for parent in self.parents(one.name):
                parent = self.filled(parent, bound)
                is_class = parent.ours and self.types[parent.name]["kind"] != "interface"
                (waiting if is_class else later).append(parent)
        self._lineages[on] = list(found.values())
        return self._lineages[on]

    def as_type(self, on: JType, name: str) -> JType | None:
        return next((t for t in self.lineage(on) if t.name == name), None)

    def external(self, on: JType | None) -> list[JType]:
        """What of other projects a class builds on."""
        return [] if on is None else [t for t in self.lineage(on) if not t.ours] if on.ours else [on]

    def is_abstract(self, key: str) -> bool:
        made = self.types[key]
        return made["kind"] in ("interface", "annotation") or "abstract" in made["mods"]

    def concretes(self, key: str) -> list[str]:
        """The classes below one that objects can be of."""
        if key not in self._concretes:
            seen, waiting = [], list(self.below.get(key, ()))
            for one in waiting:
                if one not in seen:
                    seen.append(one)
                    waiting += self.below.get(one, ())
            self._concretes[key] = sorted(k for k in seen if not self.is_abstract(k))
        return self._concretes[key]

    def annotations(self, listed: list) -> dict[str, dict]:
        return {a[0].rpartition(".")[2]: a[1] for a in listed}

    # --- methods ------------------------------------------------------------------

    def look_up(self, on: JType, name: str, args: list[JType | None] | None) -> list[Target]:
        """The methods of that name which fit the arguments best, those of a
        class before those above it; more than one if the arguments do not
        tell them apart."""
        count = None if args is None else len(args)
        found: list[tuple[int, Target]] = []
        for owner in self.lineage(on):
            if not owner.ours:
                continue
            path = self.paths[owner.name]
            for number in self.methods[owner.name].get(name, ()):
                method = self.method(path, number)
                params = method["params"]
                many = bool(params) and params[-1][3]
                if count is None or len(params) == count or many and count >= len(params) - 1:
                    score = many * 50 if args is None else self._fits(params, args, path, owner, method)
                    if score is not None:
                        found.append((score, Target(path, number, owner.name, on)))
        best = min((score for score, _ in found), default=0)
        targets = [t for score, t in found if score == best]
        owner = next((t.owner for t in targets if self.of(t)["body"]), targets[0].owner if targets else "")
        return [t for t in targets if t.owner == owner]

    def _fits(self, params: list, args: list[JType | None], path: str, owner: JType, method: dict) -> int | None:
        """How far the arguments are from what a method takes; None if it
        cannot take them."""
        total, packed = 0, bool(params) and params[-1][3] and len(args) != len(params)
        bound = self.bound(owner) | {name: None for name, _ in method["types"]}
        for at, arg in enumerate(args):
            param = params[min(at, len(params) - 1)]
            wanted = self.type_of(param[0], path, self.types[owner.name]["name"], bound)
            if arg is None or wanted is None:
                total += 10
                packed |= param[3]
                continue
            far = self._distance(arg, wanted)
            if param[3] and wanted.dims and (far is None or len(args) != len(params)):
                far = self._distance(arg, wanted._replace(dims=wanted.dims - 1))
                packed = True
            if far is None:
                return None
            total += far
        # Methods that Java must make an array for come after all others.
        return total + packed * 50

    def _distance(self, given: JType, wanted: JType) -> int | None:
        if given.seen:
            given = self.as_type(given, given.seen) or given
        if given.name == "<lambda>":
            return None if wanted.last in _PLAIN or wanted.dims else 1
        if wanted.name in ("Object", "java.lang.Object"):
            return 20 * (given.last != "Object")
        if given.dims != wanted.dims:
            return None
        one, other = (_BOXED.get(t.last, t.last) if not t.ours else t.name for t in (given, wanted))
        # Java boxes only if nothing fits without it, and then never widens.
        boxed = 8 if (given.last in _BOXED) != (wanted.last in _BOXED) and one in _WIDER else 0
        if one == other:
            return boxed
        if one in _WIDER and other in _WIDER:
            return _WIDER[other] - _WIDER[one] + boxed \
                if _WIDER[other] > _WIDER[one] and wanted.last not in _BOXED else None
        if given.last in _PLAIN and wanted.last in _PLAIN or given.last in _PLAIN and wanted.ours:
            return None
        if given.ours:
            names = [t.name for t in self.lineage(given)]
            if wanted.name in names:
                return names.index(wanted.name)
            if wanted.ours:
                return None if self.types[given.name]["kind"] != "interface" else 15
            return None if wanted.last in _PLAIN | _LISTS | _MAPS else 15
        if wanted.ours:
            return None if given.last in _LISTS | _MAPS else 15
        if given.last in _MAPS and wanted.last in _LISTS or given.last in _LISTS and wanted.last in _MAPS:
            return None
        if wanted.last in _PLAIN and given.last in _LISTS | _MAPS:
            return None
        return 5

    def runs(self, on: JType, name: str, args: list[JType | None] | None) -> list[tuple[Target, str]]:
        """What a call on an object may run, and how sure that is."""
        first = []
        if on.seen:
            on, above = on._replace(seen=""), self.as_type(on, on.seen)
            if above:
                first = [(t if {"static", "private"} & {*self.of(t)["mods"]} else next(
                    iter(self._same_method(on.name, t, on)), t))._replace(on=on)
                    for t in self.look_up(above, name, args)]
        first = first or self.look_up(on, name, args)
        if not first:
            return []
        if on.exact or name == "<init>" or any({"static", "private"} & {*self.of(t)["mods"]} for t in first):
            return [(t, SURE if len(first) == 1 else ONE_OF) for t in first]
        if len(first) > 1:  # not told apart; those below are not asked for too
            return [(t, ONE_OF) for t in first]
        target = first[0]
        own = not self.is_abstract(on.name)
        if not own and not self.of(target)["body"]:
            return [(target, SURE)]  # see ``implementations``
        found = self.implementations(target)
        if own:
            return [(target, SURE), *((t, BELOW) for t in found
                                      if (t.path, t.method) != (target.path, target.method))]
        return [(t, SURE if len(found) == 1 else ONE_OF) for t in found] or [(target, SURE)]

    def implementations(self, target: Target) -> list[Target]:
        """The methods that classes below have for one."""
        if target not in self._below_of:
            found: dict[tuple, Target] = {}
            for key in self.concretes(target.on.name):
                if self._may_be(key, target.on):
                    for one in self._same_method(key, target):
                        # Written once for several classes, it may do other things in each.
                        apart = one.owner != key and (
                            self.types[one.owner]["params"] or self.is_abstract(one.owner))
                        found.setdefault((one.path, one.method, apart and key), one)
            self._below_of[target] = [t for t in found.values() if self.of(t)["body"]]
        return self._below_of[target]

    def _may_be(self, key: str, on: JType) -> bool:
        """Whether type arguments allow an object to be of that class."""
        if not on.args or (seen := self.as_type(JType(key), on.name)) is None:
            return True
        return all(a is None or b is None or a.name == b.name or not a.ours or not b.ours
                   or a.name in [t.name for t in self.lineage(b)] or b.name in [t.name for t in self.lineage(a)]
                   for a, b in zip(on.args, seen.args))

    def _same_method(self, key: str, target: Target, on: JType | None = None) -> list[Target]:
        """The method that a class below has for one above."""
        method = self.of(target)
        on = on or JType(key, exact=True)
        owner = self.as_type(on, target.owner)
        around = self.types[target.owner]["name"]
        bound = (self.bound(owner) if owner else {}) | {name: None for name, _ in method["types"]}
        return self.look_up(on, method["name"], [
            self.type_of(p[0], target.path, around, bound) for p in method["params"]])[:1]

    def marked(self, key: str) -> Iterator[tuple[Target, str, list, bool]]:
        """The methods of a class with their annotations and the file of
        those; for a bean also what it takes over from classes above, last
        whether that is written again below without the annotations."""
        on, seen = JType(key, exact=True), set()
        for owner in self.lineage(on):
            if not owner.ours or owner.name != key and not self.is_bean(key):
                continue
            path = self.paths[owner.name]
            for number in self.types[owner.name]["methods"]:
                target = Target(path, number, owner.name, on)
                listed = self.method(path, number)["annotations"]
                if not listed or "private" in self.method(path, number)["mods"] and owner.name != key:
                    continue
                runs = next(iter(self._same_method(key, target)), target) if owner.name != key else target
                if (runs.path, runs.method) not in seen:
                    seen.add((runs.path, runs.method))
                    yield runs, path, listed, runs.method != number or runs.path != path

    # --- which object is put in ---------------------------------------------------

    def bean_name(self, key: str) -> str | None:
        """What Spring calls a class that it makes itself."""
        made = self.types[key]
        for name, given in self.annotations(made["annotations"]).items():
            if name in _BEANS:
                value = self.text(self.paths[key], given["value"], JType(key)) if "value" in given else ""
                short = made["name"].rpartition(".")[2]
                return value or (short if short[:2].isupper() else short[:1].lower() + short[1:])
        return None

    def is_bean(self, key: str) -> bool:
        self.beans("")
        return key in self._bean_types

    def beans(self, name: str) -> list[JType]:
        """The objects that Spring keeps under a name."""
        if self._beans is None:
            self._beans = {}
            for key, made in self.types.items():
                if is_test_file(path := self.paths[key]):
                    continue
                if own := self.bean_name(key):
                    self._beans.setdefault(own, []).append(JType(key, exact=True))
                for method in (self.method(path, n) for n in made["methods"]):
                    if (given := self.annotations(method["annotations"]).get("Bean")) is None:
                        continue
                    told = given.get("value", given.get("name"))
                    type_ = self.type_of(method["returns"], path, made["name"])
                    if type_ and type_.ours:
                        for called in self.texts(path, told, JType(key)) if told is not None else [method["name"]]:
                            self._beans.setdefault(called, []).append(type_)
            self._bean_types = {t.name for listed in self._beans.values() for t in listed}
        return self._beans.get(name, [])

    def injected(self, type_: JType | None, name: str, listed: list, path: str, on: JType) -> JType | None:
        """The class of a field, if annotations or its name choose one of several."""
        if type_ is None or not type_.ours or type_.dims:
            return type_
        below = [k for k in self.concretes(type_.name) if self._may_be(k, type_)]
        if len(below) + (not self.is_abstract(type_.name)) < 2:
            return type_
        known = self.annotations(listed)
        wanted = None
        for word, field in (("Qualifier", "value"), ("Resource", "name"), ("Named", "value")):
            if field in known.get(word, {}):
                wanted = self.text(path, known[word][field], on)
        names = {self.bean_name(k): k for k in below}
        if wanted:
            return JType(names[wanted], exact=True) if wanted in names else type_
        if None in names or not known.keys() & {"Autowired", "Resource", "Inject"} and not name:
            return type_
        first = [k for k in below if "Primary" in self.annotations(self.types[k]["annotations"])]
        chosen = first[0] if len(first) == 1 and "Resource" not in known else names.get(name)
        return JType(chosen, exact=True) if chosen else type_

    # --- expressions ----------------------------------------------------------------

    def field(self, on: JType, name: str) -> tuple[JType, dict] | None:
        for owner in self.lineage(on):
            if owner.ours and (found := self.fields[owner.name].get(name)):
                return owner, found
        return None

    def field_type(self, on: JType, name: str) -> JType | None:
        if found := self.field(on, name):
            owner, field = found
            path = self.paths[owner.name]
            type_ = self.type_of(field["type"], path, self.types[owner.name]["name"], self.bound(owner))
            if field["value"] is not None and self.node(path, field["value"])[0] == "new":
                return self._declared(self.eval(path, field["value"], owner), type_)
            listed = field["annotations"]
            if not self.annotations(listed).keys() & {"Qualifier", "Named"}:
                # Lombok may copy it; written out, the constructor has it.
                for number in self.methods[owner.name].get("<init>", ()):
                    for param in self.method(path, number)["params"]:
                        if param[1] == name:
                            listed = listed + param[2]
            return self._declared(self.injected(type_, name, listed, path, owner), type_)
        for owner in self.external(on):
            if name == "baseMapper" and owner.last in ("ServiceImpl", "CrudRepository") and owner.args:
                return owner.args[0]
        return None

    def _from(self, on: JType, home: str) -> JType:
        """An object as the code of a class above sees it."""
        return on._replace(seen=home) if home != on.name and self.as_type(on, home) else on

    @staticmethod
    def _declared(made: JType | None, type_: JType | None) -> JType | None:
        """An object of a known class, in a variable of maybe another type."""
        return made._replace(seen=type_.name) if made and type_ and made.ours and type_.ours \
            and made.name != type_.name else made or type_

    def around(self, on: JType, path: str, home: str) -> Iterator[JType]:
        """What a bare name may belong to: the object, then the classes around."""
        yield on
        outer = self.types[home]["around"]
        while outer:
            yield JType(f"{path}:{outer}")
            outer = outer.rpartition(".")[0]

    def eval(self, path: str, number: int, on: JType, depth: int = 0) -> JType | None:
        """The type of what an expression gives, for an object ``on``."""
        key = path, number, on
        if key in self._evals:
            return self._evals[key]
        if key in self._busy or depth > _DEPTH:
            return None
        self._busy.add(key)
        try:
            found = self._eval(path, number, on, depth + 1)
        finally:
            self._busy.discard(key)
        self._evals[key] = found
        return found

    def _home(self, on: JType, path: str, number: int) -> str:
        """The class written in this file that the object is seen as, in an expression."""
        if (key := (path, on)) not in self._homes:
            self._homes[key] = [(self.types[t.name]["nodes"], t.name) for t in self.lineage(on)
                                if t.ours and self.paths[t.name] == path]
        around = [(first, name) for (first, last), name in self._homes[key] if first <= number < last]
        if around:
            return max(around)[1]
        if on.ours and self.paths[on.name] == path:
            return on.name
        for one in self.lineage(on):
            if one.ours and self.paths[one.name] == path:
                return one.name
        return on.name

    def _scope(self, path: str, on: JType, number: int) -> tuple[str, dict]:
        home = self._home(on, path, number)
        seen = self.as_type(on, home) or JType(home)
        return self.types[home]["name"], self.bound(seen)

    def written(self, type_: list | None, path: str, on: JType, number: int) -> JType | None:
        """A type in the code of a class, whose parameters the object settles."""
        name, bound = self._scope(path, on, number)
        return self.type_of(type_, path, name, bound)

    def _eval(self, path: str, number: int, on: JType, depth: int) -> JType | None:
        kind, *rest = self.node(path, number)
        if kind == "s":
            return STRING
        if kind == "k":
            return JType(rest[0]) if rest[0] != "?" else None
        if kind == "this":
            if rest[0]:
                return JType(self.named(rest[0], path, self._scope(path, on, number)[0]))
            return self._from(on, self._home(on, path, number))
        if kind == "super":
            home = self.as_type(on, self._home(on, path, number))
            above = [self.filled(p, self.bound(home)) for p in self.parents(home.name)] if home else []
            return above[0]._replace(exact=True) if above else None
        if kind == "l":
            return self._local(path, rest[0], on, depth, number)
        if kind == "n":
            name = rest[0]
            home = self._home(on, path, number)
            # A field of the class that says it, not one of that name below.
            for owner in self.around(self.as_type(on, home) or on, path, home):
                if (found := self.field_type(owner, name)) or self.field(owner, name):
                    return found
            if (owner := self.statics[path].get(name)) and (found := self.type_named(owner, path, on, number)):
                return self.field_type(found, name)
            # Written by an annotation of Lombok, such as @Slf4j.
            return JType("Logger") if name == "log" else None
        if kind == ".":
            inner = self.eval(path, rest[0], on, depth) or self.class_named(path, rest[0], on)
            if inner is None:
                return None
            if inner.dims:
                return JType("int")
            return self.field_type(inner, rest[1]) if inner.ours else None
        if kind == "new":
            made = self.written(rest[0], path, on, number)
            return made and made._replace(exact=True)
        if kind == "cast":
            return self.written(rest[0], path, on, number)
        if kind == "cls":
            return JType("Class", (self.written(rest[0], path, on, number),))
        if kind == "+":
            types = [self.eval(path, p, on, depth) for p in rest[0]]
            if any(t is not None and t.last == "String" for t in types):
                return STRING
            return next((t for t in types if t), None)
        if kind == "?":
            found = [t for p in rest[0] if (t := self.eval(path, p, on, depth))]
            return found[0]._replace(exact=False) if found and any(t != found[0] for t in found) else \
                found[0] if found else None
        if kind == "i":
            array = self.eval(path, rest[0], on, depth)
            return array._replace(dims=array.dims - 1) if array and array.dims else None
        if kind in ("lam", "ref"):
            return JType("<lambda>")
        if kind == "c":
            return self._called(path, number, on, depth)
        return None

    def type_named(self, name: str, path: str, on: JType, number: int) -> JType | None:
        key = self.named(name, path, self._scope(path, on, number)[0])
        return JType(key) if ":" in key or key != name or name[:1].isupper() else None

    def class_named(self, path: str, number: int, on: JType) -> JType | None:
        """The class that a name in front of a "." is."""
        kind, *rest = self.node(path, number)
        if kind == "n":
            return self.type_named(rest[0], path, on, number) if rest[0][:1].isupper() or \
                f"{path}:{rest[0]}" in self.types else None
        if kind == "." and (dotted := self.dotted(path, number)):
            key = self.named(dotted, path, self._scope(path, on, number)[0])
            return JType(key) if ":" in key or dotted.rpartition(".")[2][:1].isupper() else None
        return None

    def referred(self, path: str, number: int, on: JType, depth: int = 0) -> JType | None:
        """What is in front of "::", an object or a class, also Page<User>."""
        inner = self.eval(path, number, on, depth)
        if self.node(path, number)[0] == "cls":
            return inner.args[0] if inner and inner.args else None
        return inner or self.class_named(path, number, on)

    def dotted(self, path: str, number: int) -> str:
        kind, *rest = self.node(path, number)
        if kind == "n":
            return rest[0]
        inner = self.dotted(path, rest[0]) if kind == "." else ""
        return f"{inner}.{rest[1]}" if inner else ""

    def _local(self, path: str, local: int, on: JType, depth: int, number: int) -> JType | None:
        type_, how, by = self.modules[path].locals[local]
        if type_ is not None:
            found = self.written(type_, path, on, number)
            if how == "e" and found and found.ours and self.node(path, by)[0] == "new" and not found.exact:
                return self._declared(self.eval(path, by, on, depth), found)
            return found
        if how == "e":
            return self.eval(path, by, on, depth)
        if how == "each":
            return self.element(self.eval(path, by, on, depth))
        if how == "lp":
            return self._lambda_param(path, *by, on, depth)
        return None

    @staticmethod
    def element(type_: JType | None) -> JType | None:
        """One of what a list, an array or an Optional holds."""
        if type_ is None:
            return None
        if type_.dims:
            return type_._replace(dims=type_.dims - 1)
        return type_.args[-1] if type_.args and not type_.ours else None

    def _lambda_param(self, path: str, call: int, arg: int, place: int, on: JType, depth: int) -> JType | None:
        """What a lambda is given, from the call it is handed to."""
        node = self.node(path, call)
        if node[0] != "c":
            return None
        for target, _ in self.targets(path, call, on, depth):
            method, owner = self.of(target), self.as_type(target.on, target.owner)
            params = method["params"]
            if arg >= len(params) or owner is None:
                continue
            bound = self.bound(owner) | self._inferred(path, call, target, on, depth)
            wanted = self.type_of(params[arg][0], target.path, self.types[owner.name]["name"], bound)
            if wanted is None:
                continue
            if wanted.ours:  # an interface of the project with one method
                for number in self.types[wanted.name]["methods"]:
                    made = self.method(self.paths[wanted.name], number)
                    if not made["body"] and place < len(made["params"]):
                        return self.type_of(made["params"][place][0], self.paths[wanted.name],
                                            self.types[wanted.name]["name"], self.bound(wanted))
                return None
            taken = _FUNCTIONS.get(wanted.last, ())
            if place < len(taken) and taken[place] < len(wanted.args):
                return wanted.args[taken[place]]
            return None
        inner = node[1] is not None and self.eval(path, node[1], on, depth)
        if not inner:
            return None
        if any(t.last.endswith("Wrapper") for t in self.external(inner)):
            return inner  # .and(w -> w.eq(…))
        if inner.ours:
            return None
        if inner.last in _MAPS and node[2] in ("forEach", "replaceAll") and len(inner.args) == 2:
            return inner.args[place] if place < 2 else None
        return self.element(inner)

    def args(self, path: str, numbers: list[int], on: JType, depth: int = 0) -> list[JType | None]:
        return [self.eval(path, a, on, depth) for a in numbers]

    def targets(self, path: str, call: int, on: JType, depth: int = 0) -> list[tuple[Target, str]]:
        """What a call, ``new`` or a reference to a method may run."""
        kind, *rest = self.node(path, call)
        if kind == "new":
            made = self.written(rest[0], path, on, call)
            return self.runs(made._replace(exact=True), "<init>", self.args(path, rest[1], on, depth)) \
                if made and made.ours else []
        if kind == "ref":
            inner = self.referred(path, rest[0], on, depth)
            return self.runs(inner, rest[1], None) if inner and inner.ours and not inner.dims else []
        obj, name, numbers = rest[0], rest[1], rest[2]
        args = self.args(path, numbers, on, depth)
        home = self._home(on, path, call)
        if name in ("<this>", "<super>"):
            if name == "<this>":
                return [(t._replace(on=on), how) for t, how in self.runs(JType(home, exact=True), "<init>", args)]
            return self._super(home, on, args)
        if obj is None:
            for owner in self.around(self._from(on, home), path, home):
                if found := self.runs(owner, name, args):
                    return found
            owners = [self.statics[path][name]] if name in self.statics[path] else [
                n for n, static in self.wide[path] if static]
            for owner in owners:
                found = self.type_named(owner, path, on, call)
                if found and found.ours and (runs := self.runs(found, name, args)):
                    return runs
            return []
        inner = self.eval(path, obj, on, depth) or self.class_named(path, obj, on)
        if inner is None or not inner.ours or inner.dims:
            return []
        if self.node(path, obj)[0] == "super":
            found = self.look_up(inner, name, args)
            return [(t._replace(on=on), SURE) for t in found[:1]]
        return self.runs(inner, name, args)

    def _super(self, home: str, on: JType, args: list[JType | None]) -> list[tuple[Target, str]]:
        """The constructor of the class above."""
        above = [p for p in self.parents(home) if p.ours and self.types[p.name]["kind"] == "class"]
        return [(t._replace(on=on), how) for t, how in self.runs(above[0], "<init>", args)] if above else []

    def implied(self, target: Target) -> list[tuple[Target, str]]:
        """What a constructor does without saying so: it gives the fields
        their first values, and calls the constructor above."""
        made = self.of(target)
        said = {node[2] for node in (self.node(target.path, n) for n in made["uses"]) if node[0] == "c"}
        if made["name"] != "<init>" or "<this>" in said:
            return []
        above = next((p.name for p in self.parents(target.owner) if p.ours), "")
        return [*([] if "<super>" in said else self._super(target.owner, target.on, [])),
                *self.defaults(above, target.on), *self._start(target.owner, target.on)]

    def _start(self, key: str, on: JType) -> list[tuple[Target, str]]:
        number = self.types[key]["start"]
        return [] if number is None else [(Target(self.paths[key], number, key, on), SURE)]

    def defaults(self, key: str, on: JType) -> list[tuple[Target, str]]:
        """The first values of fields, for classes that write no constructor."""
        found, seen = [], set()
        while key and key not in seen and self.types[key]["kind"] == "class" and "<init>" not in self.methods[key]:
            seen.add(key)
            found += self._start(key, on)
            key = next((p.name for p in self.parents(key) if p.ours and self.types[p.name]["kind"] == "class"), "")
        return found

    def _inferred(self, path: str, number: int, target: Target, on: JType, depth: int) -> dict[str, JType | None]:
        """The type parameters of a method itself, from what it is given."""
        node, method = self.node(path, number), self.of(target)
        found: dict[str, JType | None] = {name: None for name, _ in method["types"]}
        if not found:
            return found
        if node[0] == "c" and node[5]:
            return dict(zip(found, (self.written(t, path, on, number) for t in node[5])))
        around = self.types[target.owner]["name"]
        own = {name: JType(f"<{name}>") for name in found}

        def match(wanted: JType | None, given: JType | None) -> None:
            if wanted is None or given is None:
                return
            if wanted.name.startswith("<"):
                found[wanted.name[1:-1]] = found[wanted.name[1:-1]] or given._replace(
                    dims=max(0, given.dims - wanted.dims), exact=False, seen="")
                return
            if given.ours and wanted.name != given.name:
                given = self.as_type(given, wanted.name) or given
            for one, other in zip(wanted.args, given.args):
                match(one, other)

        for param, one in zip(method["params"], node[3] if node[0] == "c" else ()):
            wanted = self.type_of(param[0], target.path, around, own)
            arg = self.eval(path, one, on, depth)
            if arg == JType("<lambda>") and wanted and wanted.args and wanted.last in (
                    "Function", "Supplier", "Callable", "BiFunction"):
                if wanted.args[-1] and wanted.args[-1].name.startswith("<"):
                    match(wanted.args[-1], self.gives(path, one, on, depth))
            elif arg != JType("<lambda>"):
                match(wanted, arg)
        return found

    def gives(self, path: str, number: int, on: JType, depth: int = 0) -> JType | None:
        """What a lambda or a reference to a method returns."""
        kind, *rest = self.node(path, number)
        if kind == "lam":
            return next((t for r in rest[1] if (t := self.eval(path, r, on, depth))), None)
        if kind == "ref":
            for target, _ in self.targets(path, number, on, depth):
                return self.returned(target) if rest[1] != "<init>" else target.on
            inner = self.referred(path, rest[0], on, depth)
            if rest[1] == "<init>":
                return inner
            return self.accessed(inner, rest[1])
        return None

    def returned(self, target: Target, more: dict | None = None) -> JType | None:
        owner = self.as_type(target.on, target.owner) or JType(target.owner)
        return self.type_of(self.of(target)["returns"], target.path, self.types[owner.name]["name"],
                            self.bound(owner) | (more or {}))

    def accessed(self, inner: JType | None, name: str) -> JType | None:
        """What a getter gives that Lombok or a record writes."""
        if inner is None or not inner.ours:
            return None
        found = self.property(inner, name)
        return self.field_type(inner, found) if found else None

    def property(self, inner: JType, name: str) -> str | None:
        """The field that a getter not written out stands for."""
        for part in (name, *(name[n:n + 1].lower() + name[n + 1:] for n, start in ((3, "get"), (2, "is"))
                             if name.startswith(start) and name[n:n + 1].isupper())):
            if self.field(inner, part):
                return part
        return None

    def _called(self, path: str, number: int, on: JType, depth: int) -> JType | None:
        node = self.node(path, number)
        _, obj, name, numbers, _, given = node
        targets = self.targets(path, number, on, depth)
        for target, _ in targets:
            if target.on.ours and (found := self.returned(target, self._inferred(path, number, target, on, depth))):
                return found
        if targets:
            return None
        inner = on if obj is None else self.eval(path, obj, on, depth) or self.class_named(path, obj, on)
        if inner is None:
            return self.written(given[0], path, on, number) if given else None
        if name == "getClass":
            return JType("Class", (inner,))
        if (found := self.accessed(inner, name)) and not numbers:
            return found
        if inner.ours and self.element_of and (found := self.element_of(inner, name)):
            return found
        if inner.ours:
            # Builders and chained setters that Lombok writes.
            if name in ("builder", "toBuilder", "build", "of", "self") or numbers and self.property(inner, name) \
                    or name.startswith("set"):
                return inner._replace(exact=False)
            for above in self.external(inner):
                if above.last.endswith(("Wrapper", "Builder")) and not name.startswith("get"):
                    return inner  # each call gives the same object again
                if above.last in ("ServiceImpl", "IService") and name == "getBaseMapper" and above.args:
                    return above.args[0] if above.last == "ServiceImpl" else None
            return None
        return self._library(path, number, inner, name, numbers, given, on, depth)

    def _library(self, path: str, number: int, inner: JType, name: str, numbers: list[int], given: list,
                 on: JType, depth: int) -> JType | None:
        """What common methods of Java's own classes and the like give."""
        last = inner.last
        if given:
            return JType(inner.name, tuple(self.written(t, path, on, number) for t in given))
        classes = [t.args[0] for t in self.args(path, numbers, on, depth) if t and t.name == "Class" and t.args]
        if last in ("List", "Set", "Arrays", "Stream", "Optional", "Collections", "Lists", "Mono", "Flux",
                    "Collectors", "Sets", "CollUtil", "ListUtil", "Objects") and not inner.args and numbers:
            first = self.eval(path, numbers[0], on, depth)
            if name in ("of", "ofNullable", "asList", "just", "singletonList", "singleton", "newArrayList",
                        "copyOf", "unmodifiableList", "requireNonNull", "getFirst", "emptyIfNull", "stream"):
                if name == "requireNonNull":
                    return first
                if name == "getFirst":
                    return self.element(first)
                spread = first and (first.dims or first.last in _LISTS and last not in ("Optional", "Mono"))
                kept = self.element(first) if spread and name != "singletonList" else first
                return JType("Optional" if last in ("Optional", "Mono") else "List", (kept,))
            return None
        if name in ("getBean", "getObject", "getService") and classes:
            return classes[0]
        if last in _MAPS and len(inner.args) == 2:
            if name in ("get", "remove", "getOrDefault", "put", "computeIfAbsent", "getValue"):
                return inner.args[1]
            if name == "getKey":
                return inner.args[0]
            if name == "values":
                return JType("Collection", (inner.args[1],))
            if name == "keySet":
                return JType("Set", (inner.args[0],))
            if name == "entrySet":
                return JType("Set", (JType("Map.Entry", inner.args),))
        held = self.element(inner)
        if name == "collect" and numbers:
            node = self.node(path, numbers[0])
            how = node[2] if node[0] == "c" else ""
            if how == "groupingBy" or how == "partitioningBy":
                return JType("Map", (self.gives(path, node[3][0], on, depth), JType("List", (held,))))
            if how == "toMap" and len(node[3]) > 1:
                return JType("Map", (self.gives(path, node[3][0], on, depth), self.gives(
                    path, node[3][1], on, depth) or (held if self.node(path, node[3][1])[0] == "c" else None)))
            return JType("List", (held,))
        if name in _MAPPED and numbers:
            return JType(inner.name, (self.gives(path, numbers[0], on, depth),))
        if name in _FLAT and numbers:
            return self.gives(path, numbers[0], on, depth)
        if name in _OPTIONAL and last not in _MAPS:
            return JType("Optional", (held,))
        if name in _MANY and held:
            return JType("List", (held,))
        if name in _ONE and held and last not in ("PageRequest",):
            return held
        if name in ("queryForObject", "findById", "readValue", "getForObject", "find", "getReference", "toBean",
                    "copyProperties", "parseObject", "selectOne", "convertValue") and classes:
            return classes[0]
        if name in ("query", "queryForList", "parseArray", "copyToList", "findAll") and classes:
            return JType("List", (classes[0],))
        if last == "String" or name in ("toString", "getName", "format", "formatted", "trim", "substring"):
            return STRING if name not in ("length", "equals", "isEmpty", "indexOf", "contains", "split") else None
        if name in _SAME or inner.args or last.endswith(("Wrapper", "Builder", "Wrappers")):
            return inner
        return None

    # --- texts ------------------------------------------------------------------------

    def text(self, path: str, number: int, on: JType) -> str:
        """A text, with HOLE for what is only known at run time."""
        return self.texts(path, number, on)[0]

    def texts(self, path: str, number: int, on: JType, depth: int = 0, adds: dict | None = None) -> list[str]:
        """Each text that an expression may be; ``adds`` has what a method
        puts at the end of its variables."""
        if depth > 12:
            return [HOLE]
        kind, *rest = self.node(path, number)

        def of(one: int) -> list[str]:
            return self.texts(path, one, on, depth + 1, adds)

        if kind == "s":
            return [rest[0]]
        if kind == "+":
            found = [""]
            for part in rest[0]:
                found = [a + b for a in found for b in of(part)][:8]
            return found
        if kind == "?":
            return list(dict.fromkeys(t for part in rest[0] for t in of(part)))[:8] or [HOLE]
        if kind == "arr":
            return [t for part in rest[0] for t in of(part)] or [""]
        if kind == "l":
            if (known := (adds or {}).get(f"={rest[0]}")) is not None:
                return known
            type_, how, by = self.modules[path].locals[rest[0]]
            first = of(by) if how == "e" else [HOLE] if how != "x" else [""]
            for part in (adds or {}).get(key := str(rest[0]), ()):
                again = isinstance(part, list)
                value = part[0] if again else part
                # In what is added, the variable is as it was before.
                pieces = self.texts(path, value, on, depth + 1, {**adds, key: (), f"={key}": first})
                if not again:
                    first = [a + b for a in first for b in pieces][:8]
                elif self._mentions(path, value, rest[0]):  # sql = sql + "…"
                    first = pieces
                else:  # sql = "…" again: one or the other
                    first = list(dict.fromkeys(first + pieces))[:8]
            return first
        if kind in ("n", "."):
            return self._constant(path, number, on, depth)
        if kind == "new" and rest[0] and rest[0][0] in ("StringBuilder", "StringBuffer", "String"):
            return of(rest[1][0]) if rest[1] and self.node(path, rest[1][0])[0] != "k" else [""]
        if kind == "cast":
            return of(rest[1])
        if kind == "c":
            obj, name, numbers = rest[0], rest[1], rest[2]
            if name in ("toString", "trim", "strip", "stripIndent", "intern") and obj is not None:
                return of(obj)
            if name == "append" and obj is not None:
                root = obj
                while self.node(path, root)[0] == "c":
                    root = self.node(path, root)[1]
                    if root is None:
                        return [HOLE]
                return of(root) if self.node(path, root)[0] == "l" else [
                    a + b for a in of(obj) for b in of(numbers[0])][:8]
            if name == "concat" and obj is not None and numbers:
                return [a + b for a in of(obj) for b in of(numbers[0])][:8]
            if name in ("asList", "of") and obj is not None and self.node(path, obj)[0] == "n" \
                    and self.node(path, obj)[1] in ("Arrays", "List", "Set"):
                return [t for part in numbers for t in of(part)] or [""]
            if name in ("format", "formatted"):
                shape = numbers[0] if name == "format" and numbers else obj
                return [re.sub(r"%(?:\d+\$)?[-#+ 0,(]*\d*(?:\.\d+)?[a-zA-Z]", HOLE, t) for t in of(shape)] \
                    if shape is not None else [HOLE]
            found = []
            for target, _ in self.targets(path, number, on)[:4]:
                method = self.of(target)
                for one in method["results"]:
                    found += self.texts(target.path, one, target.on, depth + 3, method["adds"])
            return list(dict.fromkeys(found))[:8] or [HOLE]
        return [HOLE]

    def _mentions(self, path: str, number: int, local: int) -> bool:
        kind, *rest = self.node(path, number)
        if kind == "c":
            return any(self._mentions(path, n, local) for n in ([rest[0]] if rest[0] is not None else []) + rest[2])
        return kind == "l" and rest[0] == local or kind in ("+", "?") and any(
            self._mentions(path, n, local) for n in rest[0])

    def _constant(self, path: str, number: int, on: JType, depth: int) -> list[str]:
        kind, *rest = self.node(path, number)
        name = rest[0] if kind == "n" else rest[1]
        owners: Iterable[JType | None]
        if kind == "n":
            owners = [*self.around(self.as_type(on, home := self._home(on, path, number)) or on, path, home)]
            if owner := self.statics[path].get(name):
                owners.append(self.type_named(owner, path, on, number))
            owners += [self.type_named(n, path, on, number) for n, static in self.wide[path] if static]
        else:
            owners = [self.class_named(path, rest[0], on) or self.eval(path, rest[0], on)]
        for owner in owners:
            if owner and owner.ours and (found := self.field(owner, name)):
                if found[1]["value"] is None:
                    return [HOLE]
                return self.texts(self.paths[found[0].name], found[1]["value"], found[0], depth + 1)
        return [HOLE]


def is_test_file(path: str) -> bool:
    return is_test_path(path) or "/src/test/" in f"/{path}" or bool(re.search(r"/src/\w*[tT]est/java/", f"/{path}"))
