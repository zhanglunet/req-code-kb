"""The requests a front end in JavaScript or TypeScript sends.

A request is a call of fetch, axios and the like, also through functions
of the project itself: these are followed until the address is known.
``HOLE`` stands for what only shows when the program runs.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Iterator
from itertools import product
from typing import NamedTuple

from .requests import place
from .sqltables import HOLE
from .tsproject import TsProject
from .tsroutes import Finder, Unit

_MOST = 8  # different texts of one expression
_MAX_DEPTH = 12
_MANY = 300  # requests of one function
_SAME = {"trim", "toString", "toUpperCase", "toLowerCase", "toLocaleString", "valueOf", "trimEnd", "trimStart"}
_VERBS = "get|post|put|patch|delete|head|options"
_FETCH_RE = re.compile(r"(?::(?:window\.|globalThis\.|self\.)?|ofetch\.(?:default\.)?|(?:node-fetch|cross-fetch|"
                       r"isomorphic-fetch|undici|expo/fetch)\.)(?:\$?fetch|ofetch|default|useFetch|useLazyFetch)$")
_CLIENT_RE = re.compile(
    r"(?::?axios|axios\.(?:default|axios)|ky(?:\.default)?|(?:umi-request|superagent)(?:\.default)?|:?\$http)"
    rf"((?:\.(?:create|extend|instance)\(\))*)(?:\.({_VERBS}|del|request))?$")
_JQUERY_RE = re.compile(rf"(?::(?:window\.)?(?:\$|jQuery)|jquery(?:\.default)?)\.(ajax|getJSON|{_VERBS})$")
_ANGULAR_RE = re.compile(rf"@angular/common/http\.HttpClient\(\)\.({_VERBS}|request)$")
_OBJECT_RE = re.compile(r"(?::(?:uni|wx|Taro|my)|@tarojs/taro\.default)\.request$")


class Param(NamedTuple):
    """Something a function is given: which one, and what of it."""

    path: str
    unit: int
    index: int
    names: tuple[str, ...] = ()
    default: tuple | None = None  # a text


Text = tuple  # of str and Param


class Request(NamedTuple):
    line: int
    methods: tuple[Text, ...]
    urls: tuple[Text, ...]


class Sent(NamedTuple):
    """A request as far as it is known: any of the methods and addresses."""

    line: int
    methods: tuple[str, ...]
    urls: tuple[str, ...]


def _join(parts: Iterable[str | Param]) -> Text:
    found: list = []
    for part in parts:
        if found and isinstance(part, str) and isinstance(found[-1], str):
            found[-1] += part
        elif part != "":
            found.append(part)
    return tuple(found)


class Requests:
    """Which requests the functions of a project send."""

    def __init__(self, project: TsProject, finder: Finder) -> None:
        self.project, self.finder = project, finder
        self.params: dict[tuple[str, int], tuple[int, int]] = {
            (path, variable): (number, index) for path, module in project.modules.items()
            for number, unit in enumerate(module.units) for index, variable in enumerate(unit["params"])}
        self._texts: dict[tuple[str, int], list[Text]] = {}
        self._found: dict[Unit, dict[Request, None]] | None = None
        self.wrapped: set[Unit] = set()  # those whose callers say what is asked for

    # --- texts

    def texts(self, path: str, number: int, depth: int = 0) -> list[Text]:
        """What an expression may read; an empty one also for nothing."""
        key = path, number
        if key not in self._texts:
            if depth > _MAX_DEPTH:
                return [(HOLE,)]
            self._texts[key] = [(HOLE,)]  # for one that is part of itself
            found = list(dict.fromkeys(self._read(path, number, depth + 1)))
            self._texts[key] = found if 0 < len(found) <= _MOST else [(HOLE,)]
        return self._texts[key]

    def _product(self, parts: list[list[Text]]) -> list[Text]:
        many = 1
        for i, part in enumerate(parts):
            many *= len(part)
            if many > _MOST:
                parts[i], many = [(HOLE,)], many // len(part)
        return [_join(p for text in texts for p in text) for texts in product(*parts)]

    def _read(self, path: str, number: int, depth: int) -> list[Text]:
        node = self.project.node(path, number)
        kind = node[0]
        if kind in ("s", "n"):
            return [_join([str(node[1])])]
        if kind == "k":
            return [()] if node[1:] in (["null"], ["undefined"], ["false"]) else [(HOLE,)]
        if kind in ("t", "+"):
            return self._product([[(p,)] if isinstance(p, str) else self.texts(path, p, depth)
                                  for p in (node[1] if kind == "t" else node[1:])])
        if kind == "?":
            return [t for part in node[1] for t in self.texts(path, part, depth)]
        if kind == "&&":
            return [(), *self.texts(path, node[2], depth)]
        if kind == "||":
            left, right = self.texts(path, node[1], depth), self.texts(path, node[2], depth)
            if len(left) == 1 and len(left[0]) == 1 and isinstance(left[0][0], Param):
                return [(left[0][0]._replace(default=text),) for text in right]
            return [t for t in left if t] + right
        if kind == "new":
            names = {v.name for v in self.project.eval(path, node[1]) if v.kind == "ext"}
            return self.texts(path, node[2][0], depth) if names & {":URL", ":Request", ":window.URL"} \
                and node[2] else [(HOLE,)]
        if kind == "c":
            return self._called(path, node, depth)
        if param := self._param(path, number):
            return [(param,)]
        if kind == "." and node[2] in ("href", "pathname") or kind == "." and node[2] == "value":
            inner = self.texts(path, node[1], depth)
            if inner != [(HOLE,)]:
                return inner
        if kind == "g":
            return [()] if node[1] == "undefined" else [(HOLE,)]
        found = [t for at in self.project.origins(path, number) if at != (path, number)
                 for t in self.texts(*at, depth)]
        return found or [(HOLE,)]

    def _called(self, path: str, node: list, depth: int) -> list[Text]:
        called, given = self.project.node(path, node[1]), node[2]
        if called[0] == "." and called[2] in _SAME:
            return self.texts(path, called[1], depth)
        if called[0] == "." and called[2] == "concat":
            return self._product([self.texts(path, p, depth) for p in (called[1], *given)])
        if called[0] == "." and called[2] == "join" and given:
            lists = self.finder._elements(path, called[1])
            if lists and len(between := self.texts(path, given[0], depth)) == 1:
                parts = [p for at in lists for p in (between, self.texts(*at, depth))][1:]
                return self._product(parts)
            return [(HOLE,)]
        if called[0] == "." and called[2] in ("replace", "replaceAll") and len(given) == 2:
            old = self.texts(path, given[0], depth)
            if len(old) == 1 and len(old[0]) == 1 and isinstance(what := old[0][0], str) and what != HOLE:
                new = self.texts(path, given[1], depth)
                return [_join(p for part in text for p in ([part] if not isinstance(part, str) else [
                    q for i, piece in enumerate(part.split(what)) for q in ((*one, piece) if i else (piece,))]))
                    for text in self.texts(path, called[1], depth) for one in new][:_MOST]
            return self.texts(path, called[1], depth)
        if called[0] == "g" and given and (called[1] in ("String", "encodeURI", "encodeURIComponent")):
            return self.texts(path, given[0], depth)
        found = []
        for value in self.project.eval(path, node[1]):
            unit = self.finder.unit(value)
            if unit is not None:
                for back in self.project.unit(unit)["returns"]:
                    found += [new for text in self.texts(unit[0], back, depth)
                              for new in self._filled(text, unit, path, given, depth)]
            elif value.kind == "ext" and re.search(r"\b(?:useMemo|computed|toValue|unref)$",
                                                   value.name) and given:
                units = self.finder.functions(path, given[0])
                found += [t for f, u in units for back in self.project.unit((f, u))["returns"]
                          for t in self.texts(f, back, depth)] if units else self.texts(path, given[0], depth)
        return found or [(HOLE,)]

    def _param(self, path: str, number: int, depth: int = 0) -> Param | None:
        """The part of a function's parameter an expression is."""
        node = self.project.node(path, number)
        if depth > _MAX_DEPTH:
            return None
        if node[0] == "v":
            _, values, _, _ = self.project.modules[path].variables[node[1]]
            if at := self.params.get((path, node[1])):
                default = self.texts(path, values[0], depth + 1) if values else [None]
                return Param(path, *at, default=default[0] if len(default) == 1 else None)
            return next((p for value in values if (p := self._param(path, value, depth + 1))), None)
        if node[0] == "." and (base := self._param(path, node[1], depth + 1)):
            return base._replace(names=(*base.names, node[2]), default=None)
        if node[0] == "||" and (base := self._param(path, node[1], depth + 1)):
            default = self.texts(path, node[2], depth + 1)
            return base._replace(default=default[0] if len(default) == 1 else None)
        return None

    def part(self, path: str, number: int, names: tuple[str, ...], depth: int = 0) -> list[Text]:
        """What an expression has under some names; nothing if it is known
        to have none."""
        if not names:
            return self.texts(path, number, depth)
        if depth > _MAX_DEPTH:
            return [(HOLE,)]
        node = self.project.node(path, number)
        if node[0] == "o":
            if names[0] in node[1]:
                return self.part(path, node[1][names[0]], names[1:], depth + 1)
            for spread in reversed(node[2]):
                if (found := self.part(path, spread, names, depth + 1)) != [()]:
                    return found
            return [()]
        if node[0] == "c" and node[2] and any(v.name == ":Object.assign" for v in self.project.eval(path, node[1])):
            left_open: list[Text] = []
            for given in reversed(node[2]):  # the last one that has it counts
                found = self.part(path, given, names, depth + 1)
                if found == [()]:
                    continue
                if left_open and len(found) == 1:  # what it is if the caller says nothing
                    return [(left_open[0][0]._replace(default=found[0]),)]
                if len(found) == 1 and len(found[0]) == 1 and isinstance(found[0][0], Param):
                    left_open = found
                else:
                    return left_open or found
            return left_open or [()]
        if node[0] in ("k", "s", "u"):
            return [()]
        if node[0] in ("&&", "||", "?"):
            return list(dict.fromkeys(t for n in (node[1] if node[0] == "?" else node[1:] if node[0] == "||" else [
                node[2]]) for t in self.part(path, n, names, depth + 1)))
        if param := self._param(path, number):
            return [(param._replace(names=(*param.names, *names), default=None),)]
        found = [t for at in self.project.origins(path, number) if at != (path, number)
                 for t in self.part(*at, names, depth + 1)]
        if not found:
            found = [t for v in self.project.eval(path, number) if v.kind == "obj" and v.index != number
                     for t in self.part(v.path, v.index, names, depth + 1)]
        return list(dict.fromkeys(found)) or [(HOLE,)]

    def _filled(self, text: Text, unit: Unit, path: str, given: list[int], depth: int = 0) -> list[Text]:
        """A text of a function with what one call gives it."""
        parts = []
        for piece in text:
            if not isinstance(piece, Param) or (piece.path, piece.unit) != unit:
                parts.append([(piece,)])
                continue
            options = self.part(path, given[piece.index], piece.names, depth + 1) \
                if piece.index < len(given) else [()]
            if options == [()] and piece.default is not None:
                options = self._filled(piece.default, unit, path, given, depth + 1) if depth < 4 else [(HOLE,)]
            parts.append(options)
        return self._product(parts)

    # --- requests

    def _sends(self, path: str, node: list) -> Iterator[tuple[list[Text], list[Text]]]:
        """Methods and addresses, if a call sends a request itself."""
        given = node[2]
        if not given:
            return
        first = self.project.node(path, given[0])

        def option(at: int, *names: str) -> list[Text]:
            for name in names:
                if at < len(given) and (found := self.part(path, given[at], (name,))) != [()]:
                    return found
            return [()]

        for value in self.project.eval(path, node[1]):
            if value.kind != "ext":
                continue
            name = value.name
            if node[0] == "new":
                if name in (":EventSource", ":window.EventSource"):
                    yield [("GET",)], self.texts(path, given[0])
            elif _FETCH_RE.match(name):
                if first[0] == "new" and len(first[2]) > 1:  # fetch(new Request(url, { method }))
                    yield self.part(path, first[2][1], ("method",)), self.texts(path, given[0])
                else:
                    yield option(1, "method"), self.texts(path, given[0])
            elif name == ":XMLHttpRequest().open" and len(given) > 1:
                yield self.texts(path, given[0]), self.texts(path, given[1])
            elif name in (":navigator.sendBeacon", ":window.navigator.sendBeacon"):
                yield [("POST",)], self.texts(path, given[0])
            elif m := _JQUERY_RE.match(name):
                whole = m[1] == "ajax" or first[0] == "o"
                yield option(0, "method", "type") if whole else [("GET" if m[1] == "getJSON" else m[1],)], \
                    option(0, "url") if whole else self.texts(path, given[0])
            elif m := _ANGULAR_RE.match(name):
                yield ([(m[1],)], self.texts(path, given[0])) if m[1] != "request" else (
                    self.texts(path, given[0]), self.texts(path, given[1]) if len(given) > 1 else [(HOLE,)])
            elif _OBJECT_RE.match(name):
                yield option(0, "method"), option(0, "url")
            elif m := _CLIENT_RE.match(name):
                if m[2] in (None, "request"):
                    # An address, or an object that has it: known from what is written or handed in.
                    of_text = first[0] in ("s", "t", "+") or any(
                        self._worded(p) if isinstance(p, Param) else p.strip(HOLE)
                        for text in self.texts(path, given[0]) for p in text)
                    methods = option(1 if of_text else 0, "method")
                    urls = self.texts(path, given[0]) if of_text else option(0, "url")
                    if not of_text and urls == [()]:
                        continue  # axios.create itself, or something else
                else:
                    methods, urls = [("DELETE" if m[2] == "del" else m[2],)], self.texts(path, given[0])
                yield methods, self._based(value, urls) if m[1] else urls

    def _based(self, value, urls: list[Text]) -> list[Text]:
        """Addresses with that in front which a client was made with."""
        node = self.project.node(value.path, value.index)
        while node[0] == "c" and (called := self.project.node(value.path, node[1]))[0] == "." \
                and called[2] not in ("create", "extend", "instance"):
            node = self.project.node(value.path, called[1])
        fronts = [()]
        if node[0] == "c" and node[2]:
            for name in ("baseURL", "prefixUrl", "baseUrl"):
                if (fronts := self.part(value.path, node[2][0], (name,))) != [()]:
                    break
        found = []
        for front, url in product(fronts, urls):
            if not front or url and isinstance(url[0], str) and re.match(r"https?://", url[0]):
                found.append(url)
                continue
            if isinstance(front[-1], str) and front[-1].endswith("/"):
                front = _join([*front[:-1], front[-1].rstrip("/")])
            slash = "" if url and (not isinstance(url[0], str) or url[0].startswith("/")) else "/"
            found.append(_join([*front, slash, *url]))
        return found[:_MOST]

    def of(self, unit: Unit) -> Iterable[Request]:
        """The requests a function sends, also through others that leave
        the address to it."""
        if self._found is None:
            self._found = {}
            self._follow()
        return self._found.get(unit, ())

    def _follow(self) -> None:
        callers: dict[Unit, list[tuple[Unit, int, list[int]]]] = {}
        new: deque[tuple[Unit, Request]] = deque()
        for path in self.finder.files:
            for at in range(len(self.project.modules[path].units)):
                unit = path, at
                for number, line, via, _ in self.project.unit(unit)["uses"]:
                    node = self.project.node(path, number)
                    if via != "call" or node[0] not in ("c", "new"):
                        continue
                    new += [(unit, Request(line, tuple(methods), tuple(urls)))
                            for methods, urls in self._sends(path, node)]
                    for other in self.finder.functions(path, node[1]) if node[0] == "c" else ():
                        callers.setdefault(other, []).append((unit, line, node[2]))
        while new:
            unit, request = new.popleft()
            found = self._found.setdefault(unit, {})
            if request in found or len(found) >= _MANY:
                continue
            found[request] = None
            around: int | None = unit[1]
            while around is not None:
                other = unit[0], around
                if (calls := callers.get(other)) and self.open(request, other):
                    self.wrapped.add(unit)
                    new += [(caller, Request(line, *(tuple(dict.fromkeys(
                        text for old in texts for text in self._filled(old, other, caller[0], given)))
                        for texts in (request.methods, request.urls)))) for caller, line, given in calls]
                around = self.project.unit(other)["parent"]

    def open(self, request: Request, unit: Unit) -> bool:
        """Whether the caller says what is asked for, not only which one:
        ``base + path`` or a method, but not ``/users/${id}``."""
        def own(piece) -> bool:
            return isinstance(piece, Param) and (piece.path, piece.unit) == unit

        if any(own(p) for text in request.methods for p in text):
            return True
        for text in request.urls:
            before = ""
            for piece in text:
                if own(piece):
                    known = [part for part in place(before)[0].split("/") if part.strip(HOLE)]
                    if "?" not in before and (not before.endswith("/") or not known or self._worded(piece)):
                        return True
                before += HOLE if isinstance(piece, Param) else piece
        return False

    def _worded(self, param: Param, seen: frozenset = frozenset()) -> bool:
        """Whether some call gives a parameter a text with words in it."""
        variable = self.project.unit((param.path, param.unit))["params"][param.index]
        if param.names or (param.path, variable) in seen:
            return False
        seen |= {(param.path, variable)}
        return any(isinstance(p, str) and re.search("[A-Za-z]", p) or isinstance(p, Param) and self._worded(p, seen)
                   for at in self.project.given.get((param.path, variable), ()) for t in self.texts(*at) for p in t)

    def sent(self, unit: Unit) -> list[Sent]:
        """The requests to be shown at a function."""
        found = []
        for request in self.of(unit):
            around: int | None = unit[1]
            units = self.project.modules[unit[0]].units
            left = False
            while around is not None:
                left = left or unit in self.wrapped and self.open(request, (unit[0], around))
                around = units[around]["parent"]
            if not left:
                known = [tuple(dict.fromkeys("".join(HOLE if isinstance(p, Param) else p for p in self._known(text))
                                             for text in texts)) for texts in (request.methods, request.urls)]
                found.append(Sent(request.line, tuple(m.upper() or "GET" for m in known[0]), known[1]))
        return found

    def _known(self, text: Text) -> Text:
        """What a parameter is if every call gives it the same."""
        found: list = []
        for piece in text:
            if isinstance(piece, Param) and not piece.names:
                variable = self.project.unit((piece.path, piece.unit))["params"][piece.index]
                given = {t for at in self.project.given.get((piece.path, variable), ())
                         for t in self.texts(*at)}
                piece = given.pop() if len(given) == 1 else (HOLE,)
                found += [HOLE if isinstance(p, Param) else p for p in piece]
            else:
                found.append(HOLE if isinstance(piece, Param) else piece)
        return tuple(found)
