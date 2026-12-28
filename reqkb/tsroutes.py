"""HTTP endpoints of JavaScript and TypeScript servers, and what else starts code there.

Knows the routes of Hono, Express, Koa, Fastify, NestJS and Next.js, and
functions that compare the path and method themselves, as Cloudflare
Workers and plain Node.js servers do. For those the conditions around a
line say which requests get there. A part of a path that only shows when
the program runs is ``<dynamic>``.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import NamedTuple

from .entries import COMMAND, HTTP, LABELS, MESSAGE, SCHEDULE, TASK
from .interfaces import DYNAMIC
from .routes import ANY
from .sqltables import HOLE
from .tsproject import EACH, TsProject, Value, _is_test, read_config
from .tstables import Tables

VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
REST = "{path:*}"  # any end of a path
PARAM = "{param}"
BEFORE, MIDDLEWARE = "before", "middleware"
BY_HAND = "自己判断路径"
_PLACED = "path", "part", "length"
_APPS = {
    "hono.Hono()": "Hono", "@hono/zod-openapi.OpenAPIHono()": "Hono", "hono/tiny.Hono()": "Hono",
    "hono/quick.Hono()": "Hono", "express.default()": "Express", "express()": "Express",
    "fastify.default()": "Fastify", "fastify.fastify()": "Fastify", "fastify.Fastify()": "Fastify",
    "fastify()": "Fastify", "fastify.FastifyInstance()": "Fastify", "koa.default()": "Koa", "koa()": "Koa",
    "itty-router.Router()": "itty-router", "itty-router.AutoRouter()": "itty-router",
    "itty-router.IttyRouter()": "itty-router", "express.Express()": "Express",
    "express.Application()": "Express"}
_ROUTERS = {
    "express.Router()": "Express", "express.default.Router()": "Express",
    "express-promise-router.default()": "Express", "koa-router.default()": "Koa",
    "@koa/router.default()": "Koa", "koa-router()": "Koa", "@koa/router()": "Koa",
    "koa-router.Router()": "Koa", "@koa/router.Router()": "Koa"}
_NEST_RE = re.compile(r"@nestjs/(?:common|schedule|microservices|bull|bullmq)\.(\w+)$")
_ANSWERS = {"end", "json", "send", "writeHead", "respondWith"}
_NOTHING = {"null", "undefined", "false", "true"}
_ROUTE_FILE_RE = re.compile(r"(?:^|/)app/(?:(.*)/)?route\.[mc]?[jt]sx?$")
_API_FILE_RE = re.compile(r"(?:^|/)pages/(api(?:/.*)?)\.[mc]?[jt]sx?$")
# Of a list of routes written as objects.
_PATHS = ("path", "url", "pattern", "route", "match", "regex", "regexp", "pathname")
_RUN = ("handler", "handle", "run", "fn", "action", "controller", "execute", "callback")
# What runs a function it is given before anything else goes on.
AT_ONCE = EACH | {"reduce", "sort", "then", "catch", "finally", "transaction", "$transaction", "Promise",
                  "from", "call", "apply", "replace", "run"}
_RESPONSE_RE = re.compile(r"(?:^|[:.])\w*Response(?:\.\w+)?\(\)$")
_MAX_FACTS = 64
Unit = tuple[str, int]  # file, index of a function in it


class Asked(NamedTuple):
    """What a request must be like. Each part may be open."""

    method: str = ""
    url: str = ""
    prefix: str = ""
    suffix: str = ""
    # Of a path taken apart at its slashes: what was cut off in front, the
    # parts known by their place, and how many there are at least and at most.
    cut: str = ""
    parts: tuple[tuple[int, str], ...] = ()
    least: int = 0
    most: int = 99

    def place(self) -> str:
        """The path, with ``REST`` where it is open."""
        if self.url:
            return self.url
        if self.parts or self.least or self.most < 99:
            known = dict(self.parts)
            size = max(self.least, *(at + 1 for at in known), 0) if known else self.least
            names = [known.get(at, "{param}") for at in range(size)]
            return "/".join([self.cut.rstrip("/"), *names, *([REST] if self.most == 99 else [])]) or "/"
        return self.prefix.rstrip("/") + "/" + REST + self.suffix if self.prefix else ""


@dataclass(frozen=True)
class Place:
    """A function, or the lines of it that a request runs."""

    path: str
    unit: int
    start: int = 0
    end: int = 0
    asked: Asked | None = None
    before: bool = False  # what comes ahead of the lines


@dataclass
class TsRoute:
    method: str
    url: str
    framework: str
    path: str
    line: int
    handler: Place | None
    kind: str = HTTP
    trigger: str = ""
    around: list[tuple[Place, int, str, str]] = field(default_factory=list)  # line, file, way
    unknown: list[str] = field(default_factory=list)
    # Functions looking closer at the path, for one with an open end: it
    # only counts if they do something for the rest as well.
    handed: list[Unit] = field(default_factory=list)
    inner: bool = False  # the same for conditions inside its lines


@dataclass
class Region:
    """Lines of a function that only run on a condition."""

    unit: int
    line: int
    start: int
    end: int
    facts: list[Asked] | None  # any of them; None if it says nothing
    about: bool  # whether the condition looks at the request's path or method
    condition: int = 0


def both(one: list[Asked] | None, other: list[Asked] | None) -> list[Asked] | None:
    if one is None or other is None:
        return other if one is None else one
    found = list(dict.fromkeys(m for a in one for b in other if (m := _merged(a, b))))
    return found if len(found) <= _MAX_FACTS else one


def _merged(a: Asked, b: Asked) -> Asked | None:
    if a.method and b.method and a.method != b.method:
        return None
    url = _narrower(a.url, b.url) if a.url and b.url else a.url or b.url
    if url is None:
        return None
    prefixes = sorted((a.prefix, b.prefix), key=len)
    if not _begins(prefixes[1], prefixes[0]) or url and not all(_begins(url, p) for p in prefixes):
        return None
    suffix = max(a.suffix, b.suffix, key=len)
    if url and suffix and not url.endswith(suffix) and "}" not in url[-1:]:
        return None
    apart = [x for x in (a, b) if x.parts or x.least or x.most < 99]
    if len(apart) == 2 and a.cut == b.cut:
        parts = dict(a.parts)
        if any(parts.setdefault(at, text) != text for at, text in b.parts):
            return None
        one = Asked(cut=a.cut, parts=tuple(sorted(parts.items())), least=max(a.least, b.least),
                    most=min(a.most, b.most))
        if one.least > one.most:
            return None
    else:
        one = apart[0] if apart else Asked()
    if one != Asked() and prefixes[1].startswith(one.cut) and "/" in (rest := prefixes[1][len(one.cut):]):
        # What the path begins with are parts as well.
        parts = dict(one.parts)
        names = [n for n in rest.rpartition("/")[0].split("/") if n]
        if any(parts.setdefault(at, text) != text for at, text in enumerate(names)):
            return None
        one = one._replace(parts=tuple(sorted(parts.items())))
    if url and apart and not _has_parts(url, one):
        return None
    if apart and not _begins(one.place(), prefixes[1]):
        return None
    if url:
        return Asked(a.method or b.method, url)
    return one._replace(method=a.method or b.method, prefix=prefixes[1], suffix=suffix)


def _narrower(one: str, other: str) -> str | None:
    """The path that is both: /a/{param} and /a/all are /a/all."""
    if one == other or DYNAMIC in one or DYNAMIC in other:
        return min(one, other, key=lambda u: DYNAMIC in u)
    open_ = sorted((u for u in (one, other) if u.endswith("/" + REST)), key=lambda u: u.count("/"))
    if open_:  # the rest is one part or more
        short, size = open_[0], open_[0].count("/")
        parts = (other if one == short else one).split("/")
        head = _narrower(short[:-len(REST) - 1], "/".join(parts[:size]))
        return None if head is None or len(parts) <= size else "/".join([head, *parts[size:]])
    pairs = list(zip(one.split("/"), other.split("/")))
    if len(one.split("/")) != len(other.split("/")) or not all(
            a == b or PARAM in (a, b) and REST not in (a, b) for a, b in pairs):
        return None
    return "/".join(b if a == PARAM else a for a, b in pairs)


def _has_parts(url: str, asked: Asked) -> bool:
    if not url.startswith(asked.cut) and "{" not in url:
        return False
    names = [n for n in url[len(asked.cut):].split("/") if n]
    open_ = REST in url
    return (open_ or asked.least <= len(names) <= asked.most) and all(
        at < len(names) and (names[at] == text or "{" in names[at]) or open_ and at >= len(names) - 1
        for at, text in asked.parts)


def _begins(text: str, start: str) -> bool:
    """Whether a path may begin so; what is not known may be anything."""
    fixed, open_, _ = text.partition("{")
    fixed, dynamic, _ = fixed.partition("<")
    return fixed.startswith(start) or bool(open_ or dynamic) and start.startswith(fixed)


def url_of(regex: str) -> list[Asked] | None:
    """The path a regular expression takes, /^\\/users\\/(\\d+)$/."""
    found = _written_paths(regex)
    return found and list(dict.fromkeys(asked for asked, _ in found))


# Which group a part is: one that may be any text, and any rest.
_GROUP_RE = re.compile("\x01\\d+([\x02\x03])")


# Around what is written out in a group, as in (\\/history)?.
_AROUND_RE = re.compile("\x01\\d+\x04|\x05")


def _plain(path: str) -> str:
    return _GROUP_RE.sub(lambda m: PARAM if m[1] == "\x02" else REST, _AROUND_RE.sub("", path))


def _written_paths(regex: str) -> list[tuple[Asked, str]] | None:
    """The paths of a regular expression, one for each choice of its
    optional parts; also with the groups that are a part marked."""
    m = re.fullmatch(r"/(.*)/[a-z]*", regex, re.S)
    if not m or not m[1].startswith("^"):
        return None
    text = re.sub(r"(?:\\?/\?|\(\?:\\?/\)\?)\$$", "$", m[1][1:])  # an optional slash at the end
    whole = text.endswith("$") and not text.endswith("\\$")
    outs = _spelled(text[:-1] if whole else text, 0)
    if outs is None:
        return None
    return [(Asked(url=plain) if whole else Asked(prefix=plain.partition("{")[0]), out)
            for out in outs for plain in (_plain(out),)]


def _spelled(text: str, group: int) -> list[str] | None:
    """What an expression without ``^`` and ``$`` takes. ``group`` counts
    those in front of it."""
    outs, at = [""], 0
    while at < len(text):
        char, inner, taken = text[at], None, group
        if char == "\\" and at + 1 < len(text):
            piece, at = text[at:at + 2], at + 2
            literal = not piece[1].isalnum()
            char = piece[1]
        elif char == "[":
            end = text.find("]", at + 2)
            if end < 0:
                return None
            literal, at = False, end + 1
        elif char == "(":
            end = _closing(text, at)
            inner, literal, at = text[at + 1:end], False, end + 1
            named = re.match(r"\?<\w+>", inner)
            captures = named or not inner.startswith("?")
            taken, group = group + 1, group + bool(captures) + len(_CAPTURE_RE.findall(inner))
            if not captures and not inner.startswith("?:"):
                return None  # looks ahead or behind
            inner = inner[named.end():] if named else inner[0 if captures else 2:]
            if ".+" in inner or ".*" in inner:
                many = text[at:at + 1] in "?*+" and at < len(text)
                at += many
                if re.match(r"\\?/", inner):  # (?:\/.*)? is the rest, or nothing
                    outs = [out + part for out in outs for part in (("", "/" + REST) if many else ("/" + REST,))]
                    if len(outs) > _MOST_SPELLED:
                        return None
                else:
                    outs = [out + (f"\x01{taken}\x03" if captures else REST) for out in outs]
                continue
        elif char in "|^$":
            return None
        else:
            literal, at = char != ".", at + 1
        many = re.match(r"[*+?]\??|\{[\d,]+\}\??", text[at:])
        at += many.end() if many else 0
        if inner is not None and many and many[0] == "?" or inner is not None and not many and "/" in inner:
            parts = _spelled(inner, taken if captures else taken - 1)
            if parts is not None:
                if captures and len(parts) == 1 and parts[0] == PARAM:
                    parts = [f"\x01{taken}\x02"]
                elif captures and "/" not in inner:
                    parts = [f"\x01{taken}\x02"]
                elif captures:
                    parts = [f"\x01{taken}\x04{part}\x05" for part in parts]
                outs = [out + part for out in outs for part in ([*parts, ""] if many else parts)]
                if len(outs) > _MOST_SPELLED:
                    return None
                continue
            if captures and "/" not in inner:
                outs = [out + part for out in outs for part in (f"\x01{taken}\x02", "")]
                if len(outs) > _MOST_SPELLED:
                    return None
                continue
        if literal and not many:
            outs = [out + char for out in outs]
        elif char == "." and many:
            outs = [out + REST for out in outs]
        else:
            new = f"\x01{taken}\x02" if inner is not None and captures and not many else PARAM
            outs = [out if out.endswith(("}", "\x02", "\x03")) else out + new for out in outs]
    return outs


_CAPTURE_RE = re.compile(r"(?<!\\)\((?!\?)|\(\?<\w+>")
_MOST_SPELLED = 8


def _closing(text: str, at: int) -> int:
    """Where the bracket opened at a place is closed."""
    depth, end = 0, at
    while end < len(text):
        if text[end] == "\\":
            end += 1
        elif text[end] == "(":
            depth += 1
        elif text[end] == ")":
            depth -= 1
            if not depth:
                break
        end += 1
    return end


def joined(*parts: str) -> str:
    """/api + users/ + :id, as one path with {id}."""
    text = "/".join(p.strip("/") for p in parts if p.strip("/"))
    text = re.sub(r"(?<![{\w]):(\w+)(?:\{[^}]*\}|\([^)]*\))?\??", r"{\1}", "/" + text)
    return re.sub(r"(?<!:)\*(\w*)$|(?<!:)\*(\w*)(?=/)", lambda m: f"{{{m[1] or m[2] or 'path'}:path}}", text)


class Finder:
    def __init__(self, project: TsProject, tables: Tables, settings: dict[str, str]) -> None:
        self.project, self.tables, self.settings = project, tables, settings
        self.files = [path for path in project.modules if not _is_test(path)]
        self.routes: list[TsRoute] = []
        self.unclear: set[tuple[str, int]] = set()
        self._regions: dict[Unit, list[Region]] = {}
        self._never: dict[Unit, list[tuple[int, int, set[str]]]] = {}  # lines, and paths that do not get there
        self._branches: dict[str, dict[int, list[dict]]] = {}
        self._parts: dict[tuple[str, int], set[int]] = {}
        self._inside = 0  # conditions looked into for one call of theirs
        self._sites: dict[tuple[str, int], list[tuple[tuple, str, str]]] = {}
        self.plugins: set[tuple] = set()  # parameters that are a Fastify app
        self.prefixes: dict[tuple, str] = {}  # given to a router later on
        self._asks: dict[tuple[str, int], tuple | None] = {}
        self.sorting: set[Unit] = set()  # functions that only tell requests apart
        self.callers: dict[Unit, list[tuple[str, int, int]]] = defaultdict(list)
        # Of those calls, the ones of a parameter: (function, file, caller, line).
        self.handed_to: set[tuple[Unit, str, int, int]] = set()
        self.listed: set[str] = set()  # paths found where they are compared
        # What runs again and again, only listed if nothing else leads there.
        self.repeated: list[TsRoute] = []
        for path in self.files:
            for index, unit in enumerate(project.modules[path].units):
                for number, line, via, _ in unit["uses"]:
                    if via == "call" and project.node(path, number)[0] == "c":
                        callee = project.node(path, project.node(path, number)[1])
                        for value in self.functions(path, project.node(path, number)[1]):
                            self.callers[value].append((path, index, line))
                            if callee[0] == "v" and project.modules[path].variables[callee[1]][3]:
                                self.handed_to.add((value, path, index, line))

    def functions(self, path: str, number: int) -> list[Unit]:
        """The functions an expression may be."""
        return sorted({unit for v in self.project.eval(path, number)
                       if (unit := self.unit(v)) is not None})

    def unit(self, value: Value) -> Unit | None:
        if value.kind == "fn":
            return value.key
        if value.kind == "def" and self.project.definition(value.key)["type"] in ("function", "method"):
            return value.path, self.project.definition(value.key)["unit"]
        return None

    def find(self) -> None:
        self._frameworks()
        self._nest()
        self._next()
        self._workers()
        self._jobs()
        self._tables_of_routes()
        self._by_hand()
        self._commands()

    # --- conditions on the request ------------------------------------------

    def asks(self, path: str, number: int, depth: int = 0) -> tuple | None:
        """Whether an expression is the request's ``path`` or ``method``,
        and what was cut off in front; or the path's ``parts`` between the
        slashes, a ``part`` or the ``length``, with the place of the first."""
        key = path, number
        if key in self._asks:
            return self._asks[key]
        self._asks[key] = None
        found = {self._ask(*at, depth) for at in self.project.origins(path, number, given=True)} \
            if depth < 8 else set()
        # path.startsWith("/api") ? path.slice(4) : path
        found = {f for f in found if f}
        found -= {("path", "") for what, cut, *_ in found if cut}
        self._asks[key] = found.pop() if len(found) == 1 else None
        return self._asks[key]

    def _ask(self, path: str, number: int, depth: int) -> tuple | None:
        node = self.project.node(path, number)
        if node[0] == ".":
            if node[2] == "method":
                base = self.project.eval(path, node[1])
                return None if any(v.kind in ("inst", "obj") for v in base) else ("method", "")
            if node[2] == "length" and (whole := self.asks(path, node[1], depth + 1)):
                return ("length", *whole[1:]) if whole[0] == "parts" else None
            if node[2] == "pathname":
                return ("path", "") if self._is_request(path, node[1]) else None
            if node[2] in ("url", "path", "originalUrl") and any(
                    v.kind == "ext" and ("IncomingMessage" in v.name) for v in
                    self.project.eval(path, node[1])):
                return "path", ""
            if node[2] == "url" and self._plain_server(path):
                return "path", ""
        elif node[0] == "x":  # req.url.split("?")[0]
            inner = self.project.node(path, node[1])
            if inner[0] == "c" and self.project.node(path, node[2]) == ["n", 0]:
                called = self.project.node(path, inner[1])
                if called[0] == "." and called[2] == "split" and inner[2] \
                        and self.tables.text(path, inner[2][0]) == "?":
                    return self.asks(path, called[1], depth + 1)
            index = self.project.node(path, node[2])
            if index[0] == "n" and (whole := self.asks(path, node[1], depth + 1)) and whole[0] == "parts":
                return "part", whole[1], whole[2] + index[1]
        elif node[0] == "c":
            called = self.project.node(path, node[1])
            if called[0] == "g" and called[1].startswith("decodeURI") and node[2]:
                return self.asks(path, node[2][0], depth + 1)
            if called[0] == "." and (whole := self.asks(path, called[1], depth + 1)):
                if whole[0] == "parts":
                    if called[2] == "filter":
                        return "parts", whole[1], max(whole[2], 0)  # without empty ones
                    by = self.project.node(path, node[2][0]) if node[2] else ["n", 0]
                    return ("parts", whole[1], whole[2] + by[1]) if called[2] == "slice" and by[0] == "n" \
                        else whole if called[2] == "map" else None
                if whole[0] == "path" and called[2] == "split" and node[2] \
                        and self.tables.text(path, node[2][0]) == "/":
                    # "/a/b" begins with an empty part.
                    return "parts", whole[1], 0 if whole[1].endswith("/") else -1
                if called[2] in ("toUpperCase", "toLowerCase", "trim", "toString", "normalize"):
                    return whole
                if whole[0] == "path" and called[2] == "replace" and len(node[2]) == 2:
                    cut = self.tables.text(path, node[2][0])
                    if cut == DYNAMIC:
                        cut = next((f.prefix or f.url for p, n in self.project.origins(path, node[2][0])
                                    for f in url_of(str(self.project.node(p, n)[-1])) or ()), "")
                    return ("path", whole[1] + cut) if "{" not in cut and self.tables.text(
                        path, node[2][1]) == "" and cut != "/" else whole
                if whole[0] == "path" and called[2] in ("slice", "substring", "substr") and len(node[2]) == 1:
                    by = self.project.node(path, node[2][0])
                    if by[0] == "n":
                        cuts = self._starts(path, by[1], called[1])
                        return ("path", whole[1] + cuts.pop()) if len(cuts) == 1 else None
                    if by[0] == "." and by[2] == "length":
                        cut = self.tables.text(path, by[1])
                        return ("path", whole[1] + cut) if cut != DYNAMIC else None
        return None

    def _starts(self, path: str, size: int, subject: int) -> set[str]:
        """What an expression is compared with in a file, of a certain length."""
        def same(a: int, b: int) -> bool:
            a, b = self.project.node(path, a), self.project.node(path, b)
            return a == b or a[0] == b[0] == "." and a[2] == b[2] and same(a[1], b[1])

        found: dict[bool, set[str]] = {True: set(), False: set()}
        for node in self.project.modules[path].nodes:
            if node[0] == "c" and node[2] and (called := self.project.node(path, node[1]))[0::2] == [
                    ".", "startsWith"]:
                found[same(called[1], subject)] |= {
                    t for t in self.tables.texts(path, node[2][0]) if len(t) == size and t[:1] == "/"}
        return found[True] or found[False]

    def _plain_server(self, path: str) -> bool:
        return any(source in ("http", "node:http", "https", "node:https", "http2", "node:http2")
                   for source, *_ in self.project.modules[path].imports)

    def _is_request(self, path: str, number: int) -> bool:
        """Whether an address is the one asked for, not that of a page."""
        node = self.project.node(path, number)
        if node[0] == "." and node[2] == "nextUrl":
            return True
        found = False
        for value in self.project.eval(path, number):
            if value.kind != "ext" or re.search(r":(?:location|window|document)\b", value.name):
                return False
            if value.name == ":URL()" and value.index >= 0:
                made = self.project.node(value.path, value.index)
                if made[0] == "new":
                    if not made[2] or not self._from_request(value.path, made[2][0]):
                        return False
                found = True
            elif re.fullmatch(r"(?:node:)?url\.(?:default\.)?parse\(\)", value.name):
                found = True
            elif value.name.endswith(".nextUrl"):
                found = True
        return found

    def _from_request(self, path: str, number: int, depth: int = 0) -> bool:
        for at, n in self.project.origins(path, number, given=True) if depth < 6 else ():
            node = self.project.node(at, n)
            if node[0] == "." and node[2] in ("url", "originalUrl", "href", "raw"):
                if not any(v.kind == "ext" and re.search(r":(?:location|window|document)\b", v.name)
                           for v in self.project.eval(at, n)):
                    return True
            parts = [p for p in node[1] if isinstance(p, int)] if node[0] == "t" else \
                node[1:] if node[0] == "+" else []
            if any(self._from_request(at, p, depth + 1) for p in parts):
                return True
        return False

    def facts(self, path: str, number: int, holds: bool, depth: int = 0) -> list[Asked] | None:
        """What a condition says of the request if it holds, or does not:
        one of a list. None if nothing is known."""
        node, kind = self.project.node(path, number), self.project.node(path, number)[0]
        if depth > 12:
            return None

        def of(part: int, hold: bool = holds) -> list[Asked] | None:
            return self.facts(path, part, hold, depth + 1)

        if kind == "not":
            return of(node[1], not holds)
        if kind in ("&&", "||"):
            if (kind == "&&") == holds:
                return both(of(node[1]), of(node[2]))
            one, other = of(node[1]), of(node[2])
            return None if one is None or other is None else list(dict.fromkeys(one + other))
        if kind in ("eq", "ne"):
            for a, b in ((node[1], node[2]), (node[2], node[1])):
                if self.project.node(path, b)[1:] in (["undefined"], ["null"]) \
                        and (asked := self.asks(path, a)) and asked[0] == "part":
                    return self._there(asked, (kind == "eq") != holds)
                if self.project.node(path, b)[1:] in (["undefined"], ["null"], [""]) \
                        and (captured := self._captured(path, a)):
                    return self._group_says(captured, (kind == "eq") != holds)
            if (kind == "eq") != holds:
                return None
            for a, b in ((node[1], node[2]), (node[2], node[1])):
                if asked := self.asks(path, a):
                    return self._equal(asked, self.tables.texts(path, b, given=True))
                if captured := self._captured(path, a):
                    return self._group_says(captured, True, self.tables.texts(path, b, given=True))
            for a, b in ((node[1], node[2]), (node[2], node[1])):
                if self.project.node(path, b)[0] == "s":
                    return self._sorted(path, a, self.project.node(path, b)[1], depth)
            return None
        if kind == "k":
            return [] if node[1:] == ["true"] and not holds or holds and node[1:] in (
                ["false"], ["null"], ["undefined"]) else None
        if kind in ("v", "x") and (asked := self.asks(path, number)) and asked[0] == "part":
            return self._there(asked, holds)
        if kind in ("v", "x", "c", "||") and (captured := self._captured(path, number)):
            return self._group_says(captured, holds)
        if kind in ("v", "d", "i"):
            found = self.project.origins(path, number, given=True)
            if len(found) == 1 and found[0] != (path, number):
                return self.facts(*found[0], holds, depth + 1)
            return None
        return self._call_says(path, node, depth) if kind == "c" and holds else None

    def _captured(self, path: str, number: int) -> tuple[list[tuple[Asked, str]], str] | None:
        """Of ``path.match(/^\\/a(?:\\/(\\w+))?$/)[1]`` the paths that may be
        there, and what finds the group in them."""
        def one(at: str, n: int) -> tuple[str, int] | None:
            found = [o for o in self.project.origins(at, n, given=True) if self.project.node(*o) not in (
                ["s", ""], ["k", "null"], ["k", "undefined"], ["g", "undefined"])]
            return found[0] if len(found) == 1 else None

        at = one(path, number)
        if at and (node := self.project.node(*at))[0] == "c" and node[2] and (
                called := self.project.node(at[0], node[1]))[0] == "g" and called[1].startswith("decodeURI"):
            at = one(at[0], node[2][0])
        if at is None or (node := self.project.node(*at))[0] != "x" \
                or (index := self.project.node(at[0], node[2]))[0] != "n" or not index[1]:
            return None
        made = one(at[0], node[1])
        if made is None or (node := self.project.node(*made))[0] != "c" or not node[2]:
            return None
        called = self.project.node(made[0], node[1])
        if called[0] != "." or called[2] not in ("match", "exec"):
            return None
        subject, regex = (called[1], node[2][0]) if called[2] == "match" else (node[2][0], called[1])
        asked = self.asks(made[0], subject)
        if not asked or asked[0] != "path":
            return None
        for p, n in self.project.origins(made[0], regex):
            written = self.project.node(p, n)
            if written[0] == "k" and written[1:] and (found := _written_paths(written[1])):
                group = f"\x01{index[1]}(?:[\x02\x03]|\x04[^\x05]*\x05)"
                if any(re.search(group, out) for _, out in found):  # a part of its own
                    # Without an end there may be more after it.
                    return [(Asked(), asked[1] + one) for a, out in found for one in (
                        (out,) if a.url or REST in _plain(out) else (out[:-1] + "\x03",) if out.endswith("\x02")
                        else (out, out + "/" + REST))], group
        return None

    def _group_says(self, captured: tuple[list[tuple[Asked, str]], str], is_there: bool,
                    texts: list[str] | None = None) -> list[Asked] | None:
        """What the path is like if a group took something, or a text."""
        outs, group = captured
        if texts is not None and any(HOLE in t for t in texts):
            return None
        found = []
        for asked, out in outs:
            taken = re.search(group, out)
            if bool(taken) != is_there:
                continue
            if texts is None or not is_there:
                found.append(asked._replace(url=_plain(out)))
                continue
            written = _plain(taken[0])
            found += [asked._replace(url=_plain(re.sub(group, lambda _: text, out))) for text in texts
                      if "{" in written or _begins(written, text.partition("{")[0])]
        # One that is always there is missing where nothing fits.
        return found if found or is_there else None

    def _there(self, asked: tuple, is_there: bool) -> list[Asked] | None:
        """Whether a path goes on to a part."""
        _, cut, at = asked
        return None if at < 0 else [Asked(cut=cut, least=at + 1)] if is_there else [Asked(cut=cut, most=at)]

    def _equal(self, asked: tuple, texts: list[str]) -> list[Asked] | None:
        what, cut, *at = asked
        if texts == [HOLE] or what == "parts":
            return None
        if what == "part":
            return [Asked(cut=cut, parts=((at[0], t),), least=at[0] + 1) for t in texts if t and HOLE not in t] \
                if at[0] >= 0 else None
        if what == "length":
            return [Asked(cut=cut, least=int(t) and int(t) + at[0], most=int(t) + at[0]) for t in texts
                    if t.isdecimal() and int(t) + at[0] >= 0]
        if what == "method":
            return [Asked(method=t.upper()) for t in texts if HOLE not in t]
        return [Asked(url=(cut + t).replace(HOLE, DYNAMIC) or "/") for t in texts if (cut + t)[:1] in ("/", HOLE, "")]

    def _elements(self, path: str, number: int) -> list[tuple[str, int]]:
        """What a list or set written out holds."""
        found = []
        for at, n in self.project.origins(path, number):
            node = self.project.node(at, n)
            if node[0] == "a":
                found += [one for p in node[1] for one in (
                    self.project.origins(at, p) if self.project.node(at, p)[0] == "..." else [(at, p)])]
            elif node[0] == "new" and node[2]:
                found += self._elements(at, node[2][0])
        return found

    def _call_says(self, path: str, node: list, depth: int) -> list[Asked] | None:
        called = self.project.node(path, node[1])
        if called[0] == "." and node[2]:
            name, first = called[2], node[2][0]
            if name in ("startsWith", "endsWith", "match") and (asked := self.asks(path, called[1])) \
                    and asked[0] == "path":
                if name == "match":
                    return self._pattern(path, first, asked[1])
                texts = [t for t in self.tables.texts(path, first, given=True) if t and HOLE not in t]
                return [Asked(prefix=asked[1] + t) if name == "startsWith" else Asked(
                    prefix=asked[1], suffix=t) for t in texts] or None
            if name == "startsWith" and (captured := self._captured(path, called[1])):
                return self._group_says(captured, True, [
                    t + REST for t in self.tables.texts(path, first, given=True)])
            if name in ("test", "exec") and (asked := self.asks(path, first)) and asked[0] == "path":
                return self._pattern(path, called[1], asked[1])
            if name in ("includes", "has") and (asked := self.asks(path, first)):
                parts = self._elements(path, called[1])
                return self._equal(asked, [t for p in parts for t in self.tables.texts(*p)]) \
                    if parts else None
            if name == "some":
                return next((self.facts(p, unit["returns"][0], True, depth + 1) for p, u in
                             self.functions(path, first) if (unit := self.project.unit((p, u)))["returns"]),
                            None)
        return self._sorted(path, None, None, depth, node)

    def _pattern(self, path: str, number: int, cut: str) -> list[Asked] | None:
        for at, n in self.project.origins(path, number):
            node = self.project.node(at, n)
            if node[0] == "k" and node[1:] and (found := url_of(node[1])):
                return [f._replace(url=f.url and cut + f.url, prefix=cut + f.prefix if not f.url else "")
                        for f in found]
        return None

    def _sorted(self, path: str, number: int | None, wanted: str | None, depth: int,
                node: list | None = None) -> list[Asked] | None:
        """What the request is like where a function of the project returns
        ``wanted``, or anything true: ``kindOf(url.pathname) === "admin"``."""
        field_name = None
        if number is not None:
            found = self.project.origins(path, number, given=True)
            if len(found) != 1:
                return None
            path, number = found[0]
            node = self.project.node(path, number)
            if node[0] == ".":
                field_name = node[2]
                found = self.project.origins(path, node[1], given=True)
                if len(found) != 1:
                    return None
                path, number = found[0]
                node = self.project.node(path, number)
            if node[0] != "c":
                return None
        units = self.functions(path, node[1])
        if len(units) != 1 or self._inside > 1:
            return self._returned(units, field_name, wanted, depth)
        # What this one call hands over.
        given, params = self.project.given, self.project.unit(units[0])["params"]
        kept = given, self.project._origins, self.tables._read, self._asks, self._regions, self._never
        self.project.given = given | {(units[0][0], v): [(path, part)] for v, part in zip(params, node[2])}
        self.project._origins, self.tables._read, self._asks, self._regions, self._never = {}, {}, {}, {}, {}
        self._inside += 1
        try:
            return self._returned(units, field_name, wanted, depth)
        finally:
            self._inside -= 1
            (self.project.given, self.project._origins, self.tables._read, self._asks, self._regions,
             self._never) = kept

    def _returned(self, units: list[Unit], field_name: str | None, wanted: str | None,
                  depth: int) -> list[Asked] | None:
        out: list[Asked] = []
        for at, index in units:
            unit = self.project.unit((at, index))
            if unit["kind"] != "function" or not unit["returns"]:
                return None
            for back, line in zip(unit["returns"], unit["answered"]):
                node = self.project.node(at, back)
                if wanted is None:
                    if node[0] == "k" and node[1:] and node[1] in _NOTHING - {"true"}:
                        continue
                    says = both(self.context(at, index, line), self.facts(at, back, True, depth + 1))
                else:
                    if node[0] == "k" and node[1:] and node[1] in _NOTHING:
                        continue
                    if field_name is not None:
                        if node[0] != "o" or field_name not in node[1]:
                            return None
                        back = node[1][field_name]
                    texts = self.tables.texts(at, back)
                    if wanted not in texts:
                        if texts == [HOLE]:
                            return None
                        continue
                    says = self.context(at, index, line)
                if says is None or says == [Asked()]:
                    return None
                out += says
            self.sorting.add((at, index))
        return list(dict.fromkeys(out)) if units else None

    def about(self, path: str, number: int, which: tuple[str, ...] = ("path", "method", "part", "length"),
              depth: int = 0) -> bool:
        """Whether a condition looks at the request's path or method."""
        node = self.project.node(path, number)
        if depth > 6:
            return False
        if (asked := self.asks(path, number)) and asked[0] in which:
            return True
        parts = node[1:] if node[0] in ("&&", "||", "eq", "ne", "not") else \
            [node[1], *node[2]] if node[0] == "c" else [node[1]] if node[0] == "." else []
        if node[0] in ("v", "d"):
            return any(self.about(*at, which, depth + 1) for at in self.project.origins(path, number)
                       if at != (path, number))
        return any(self.about(path, p, which, depth + 1) for p in parts)

    def _on_captured(self, path: str, number: int) -> bool:
        """Whether a condition is about a part that an expression took out."""
        node = self.project.node(path, number)
        if node[0] in ("&&", "||", "eq", "ne", "not"):
            return any(self._on_captured(path, n) for n in node[1:])
        if node[0] == "c" and (called := self.project.node(path, node[1]))[0] == ".":
            return self._on_captured(path, called[1])
        return node[0] in ("v", "x") and self._captured(path, number) is not None

    def regions(self, path: str, unit: int) -> list[Region]:
        """The lines of a function that depend on a condition."""
        if path not in self._branches:
            self._branches[path] = by = defaultdict(list)
            for branch in self.project.modules[path].branches:
                by[branch["unit"]].append(branch)
        key = path, unit
        if key not in self._regions:
            self._regions[key], self._never[key] = [], []
            found = self._regions[key]
            for branch in self._branches[path].get(unit, ()):
                condition, line = branch["if"], branch["line"]
                about, holds = self.about(path, condition), self.facts(path, condition, True)
                about = about or self._on_captured(path, condition) and bool(
                    holds or self.facts(path, condition, False))
                found.append(Region(unit, line, line, branch["end"], holds, about, condition))
                for start, end in filter(None, (branch["else"], branch["rest"] and (
                        branch["end"] + 1, branch["rest"]))):
                    says = self.facts(path, condition, False)
                    if never := self._only_for(path, condition):
                        self._never[key].append((start, end, never))
                    if says is not None:
                        found.append(Region(unit, line, start, end, says, about, condition))
        return self._regions[key]

    def _only_for(self, path: str, condition: int) -> set[str]:
        """The paths a condition always holds for: it is just a part that
        an expression with nothing optional took out."""
        captured = self._captured(path, condition) if self.project.node(path, condition)[0] in ("v", "x") else None
        if captured is None or not all(re.search(captured[1], out) for _, out in captured[0]):
            return set()
        return {_plain(out) for _, out in captured[0]}

    def _branches_of(self, path: str) -> list[int]:
        self.regions(path, 0)
        return sorted(self._branches[path])

    def context(self, path: str, unit: int, line: int, without: Region | None = None) -> list[Asked]:
        """What a request is like that gets to a line."""
        found: list[Asked] = [Asked()]
        for region in self.regions(path, unit):
            if region is not without and region.start <= line <= region.end:
                found = both(found, region.facts)
        for start, end, never in self._never[path, unit]:
            if start <= line <= end:
                found = [one for one in found if one.url not in never]
        module = self.project.modules[path]
        made = module.units[unit]
        if made["def"] is None and made["parent"]:
            found = both(found, self.context(path, made["parent"], made["line"]))
        return found

    def passed(self, path: str, unit: int, line: int, to: int, number: int) -> bool:
        """Whether a use on a line may have run when a later one is
        reached: not in a branch that ends the function, but in its
        condition, as of ``if (!(await allowed(env))) return no();``."""
        return not any(b["unit"] == unit and b["leaves"] and b["line"] <= line <= b["end"]
                       and not b["line"] <= to <= b["end"] and line != to
                       and not (line == b["line"] and number in self._within(path, b["if"]))
                       for b in self.project.modules[path].branches)

    def _within(self, path: str, number: int) -> set[int]:
        """The nodes an expression is made of."""
        if (path, number) not in self._parts:
            self._parts[path, number] = found = set()
            waiting = [number]
            while waiting:
                at = waiting.pop()
                if at in found:
                    continue
                found.add(at)
                node = self.project.node(path, at)
                if node[0] in ("&&", "||", "eq", "ne", "not", "x", "+"):
                    waiting += node[1:]
                elif node[0] in ("c", "new"):
                    waiting += [node[1], *node[2]]
                elif node[0] == ".":
                    waiting.append(node[1])
                elif node[0] in ("?", "a", "t"):
                    waiting += [n for n in node[1] if isinstance(n, int)]
                elif node[0] == "o":
                    waiting += [*node[1].values(), *node[2]]
        return self._parts[path, number]

    def fits(self, asked: Asked, path: str, unit: int, line: int) -> bool:
        """Whether a request may get to a line."""
        # What only runs for /a/all is not part of /a/{param} if it is listed itself.
        return any((both_ := _merged(asked, one)) and (not asked.url or DYNAMIC in asked.url or REST in asked.url
                                                       or both_.url == asked.url or both_.url not in self.listed)
                   for one in self.context(path, unit, line))

    # --- functions that compare the path themselves --------------------------

    def home(self, path: str, unit: int) -> int:
        """The named function an unnamed one is written in."""
        units = self.project.modules[path].units
        while units[unit]["def"] is None and units[unit]["parent"]:
            unit = units[unit]["parent"]
        return unit

    def _answers(self, path: str, region: Region) -> bool:
        """Whether the lines answer the request, other than where another
        look at it is taken."""
        inner = [r for r in self.regions(path, region.unit) if r is not region and r.about
                 and region.start <= r.start and r.end <= region.end and (r.start, r.end) != (
                     region.start, region.end) or r is not region and r.about and r.facts is None
                 and region.start <= r.start and r.end <= region.end]
        unit = self.project.modules[path].units[region.unit]

        def own(line: int) -> bool:
            return region.start <= line <= region.end and not any(r.start <= line <= r.end for r in inner)

        for back, line in zip(unit["returns"], unit["answered"]):
            if own(line) and self._may_answer(path, back):
                return True
        return any(own(line) and via == "call" and called in _ANSWERS
                   for _, line, via, called in unit["uses"])

    def _may_answer(self, path: str, number: int) -> bool:
        """Whether a value may be an answer, and not a word on the path."""
        node = self.project.node(path, number)
        if node[0] == "?":
            return any(self._may_answer(path, n) for n in node[1])
        if node[0] == "v" and self.project.modules[path].variables[node[1]][3]:
            return False  # what the function was given
        called = self.project.node(path, node[1]) if node[0] == "c" else [""]
        return node[0] not in ("s", "n", "k", "u", "not", "eq", "ne", "t", "a", "o") and not (
            called[0] == "v" and self.project.modules[path].variables[called[1]][0] == "next")

    def _reached(self, path: str, unit: int, depth: int = 0,
                 seen: frozenset = frozenset()) -> list[Asked] | None:
        """What requests are like when they get to a function at all."""
        out: list[Asked] = []
        places = [(p, u, line) for p, u, line in self.callers.get((path, unit), ())
                  if (p, u) not in seen and (p, u) != (path, unit)]
        if not places or depth > 5:
            return None
        for p, u, line in places:
            above = self._reached(p, self.home(p, u), depth + 1, seen | {(path, unit)})
            here = both(self.context(p, u, line), above)
            if here == [Asked()] or here is None:
                return None
            out += here
        return list(dict.fromkeys(out)) or None

    def _answered_by(self, path: str, number: int) -> set[Unit]:
        """The functions whose result a condition is about."""
        node = self.project.node(path, number)
        if node[0] == "not":
            return self._answered_by(path, node[1])
        if node[0] in ("eq", "ne"):
            return self._answered_by(path, node[1]) | self._answered_by(path, node[2])
        return {unit for at, n in self.project.origins(path, number)
                if (made := self.project.node(at, n))[0] == "c" for unit in self.functions(at, made[1])}

    def _answering(self) -> set[Unit]:
        """Of the functions whose result a condition looks at, those that
        answer the request: ``const done = await notes(request); if (done)
        return done;``. The others only tell what is asked for."""
        def responds(unit: Unit) -> bool:
            made = self.project.unit(unit)
            values = [made["gives"]] if made["gives"] is not None else made["returns"]
            return any(v.kind == "ext" and _RESPONSE_RE.search(v.name)
                       for n in values for v in self.project.eval(unit[0], n)) or any(
                           via == "call" and called in _ANSWERS - {"json"} for _, _, via, called in made["uses"])

        found, before = {unit for unit in self.sorting if responds(unit)}, None
        while before != len(found):  # or what they return is handed on as the answer
            before = len(found)
            for unit in self.sorting - found:
                for path, above, _ in self.callers.get(unit, ()):
                    if (path, above) not in self.sorting - found and any(
                            (node := self.project.node(at, n))[0] == "c" and unit in self.functions(at, node[1])
                            for back in self.project.unit((path, above))["returns"]
                            for at, n in self.project.origins(path, back)):
                        found.add(unit)
        return found

    def _by_hand(self) -> None:
        found: dict[tuple[str, str, Unit], tuple[Region, Asked]] = {}

        def closer_than(path: str, new: Region, old: Region) -> bool:
            """The innermost lines say most; of others those that do not only refuse."""
            sizes = new.end - new.start, old.end - old.start
            if new.start <= old.start and old.end <= new.end or old.start <= new.start and new.end <= old.end:
                return sizes[0] <= sizes[1]
            return (self._only_refuses(path, new), sizes[0]) <= (self._only_refuses(path, old), sizes[1])

        framed = {(r.handler.path, r.handler.unit) for r in self.routes if r.handler}
        for path in self.files:
            for branch in self.project.modules[path].branches:
                if self.about(path, branch["if"], _PLACED) and all(
                        self.facts(path, branch["if"], holds) is None for holds in (True, False)) \
                        and not any(a.place() for a in self.context(path, branch["unit"], branch["line"])) \
                        and self._answers(path, Region(branch["unit"], branch["line"], branch["line"],
                                                       branch["end"], None, True)):
                    self.unclear.add((path, branch["line"]))
            for unit in self._branches_of(path):
                regions = self.regions(path, unit)
                if not any(r.about and r.facts for r in regions) or (path, unit) in framed \
                        or (path, self.home(path, unit)) in framed:
                    continue
                above = self._reached(path, self.home(path, unit))
                for region in regions:
                    if not region.facts or not region.about or not self._answers(path, region):
                        continue
                    here = both(self.context(path, unit, region.start, region), region.facts)
                    only_method = all(not one.place() for one in region.facts)
                    if not only_method and not all(one.place() for one in region.facts):
                        continue  # method === "GET" || OPEN.has(path)
                    if only_method and any(
                            r.facts is None and r.start <= region.start and region.end <= r.end and r is not region
                            and self.about(path, r.condition, _PLACED) for r in regions):
                        continue  # for which path is not known
                    for asked in both(here, above) or here:
                        if (url := asked.place()) and not (only_method and REST in url):
                            key = asked.method or ANY, url, (path, unit)
                            old = found.get(key)
                            if old is None or closer_than(path, region, old[0]):
                                found[key] = region, asked
        answering = self._answering()
        kept = [(m, u, at, *what) for (m, u, at), what in found.items() if at not in self.sorting - answering]
        # ``if (done) return done;`` only hands on what is answered elsewhere.
        handing = {id(r): r for _, _, at, r, _ in kept if self._answered_by(at[0], r.condition) & answering}
        own = {(m, u) for m, u, _, r, _ in kept if id(r) not in handing}
        kept = [one for one in kept if id(one[3]) not in handing or one[:2] not in own]
        exact = {(m, u) for m, u, *_ in kept if REST not in u}
        self.listed = {u for _, u, *_ in kept}
        for method, url, (path, unit), region, asked in kept:
            if method == ANY and any(u == url and m != ANY for m, u, at, *_ in kept
                                     if at != (path, unit) or REST not in url):
                continue
            closer = [(p, u) for p, u in self._run_in(path, region) if any(
                r.about and r.facts for r in self.regions(p, u))] if REST in url and any(
                    u.startswith(url.partition("{")[0]) and u.endswith(asked.suffix)
                    and method in (ANY, m) for m, u in exact) else []
            if closer and self._answers_itself(path, region, closer):
                closer = []
            place = Place(path, unit, region.start, region.end, asked)
            inside = any(at == (path, unit) and r is not region and region.start <= r.start
                         and r.end <= region.end for _, _, at, r, _ in kept)
            route = TsRoute(method, url, self._server(path, unit), path, region.line, place, handed=closer,
                            inner=inside and (REST in url or region.start > region.line))
            route.around = [(p, line, at, BEFORE) for p, line, at in self._ahead(place, region.line)]
            self.routes.append(route)

    def _answers_itself(self, path: str, region: Region, closer: list[Unit]) -> bool:
        """Whether lines answer with more than what other functions give
        back, and other than that nothing is there."""
        unit = self.project.modules[path].units[region.unit]
        for back, line in zip(unit["returns"], unit["answered"]):
            if not region.start <= line <= region.end or not self._may_answer(path, back):
                continue
            made = [(at, node) for at, n in self.project.origins(path, back)
                    if (node := self.project.node(at, n))[0] in ("c", "new")]
            if made and not any(set(self.functions(at, node[1])) & set(closer) for at, node in made) \
                    and not any(self._refuses(at, node) for at, node in made):
                return True
        return False

    def _only_refuses(self, path: str, region: Region) -> bool:
        """Whether lines give no other answer than an error, as those that
        check who may see something."""
        unit = self.project.modules[path].units[region.unit]
        made = [self.project.origins(path, back) for back, line in zip(unit["returns"], unit["answered"])
                if region.start <= line <= region.end and self._may_answer(path, back)]
        return bool(made) and all((node := self.project.node(at, n))[0] in ("c", "new") and self._refuses(at, node)
                                  for found in made for at, n in found)

    def _refuses(self, path: str, node: list) -> bool:
        given = [self.project.node(path, n) for n in node[2]]
        given += [self.project.node(path, one[1]["status"]) for one in given if one[0] == "o" and "status" in one[1]]
        return any(one[0] == "n" and one[1] in (400, 401, 403, 404, 405) for one in given)

    def _tables_of_routes(self) -> None:
        """Lists like ``[{ method: "GET", path: "/a", handler }, ...]``."""
        cuts: dict[str, set[str]] = defaultdict(set)  # what is cut off a path compared with each
        found = []
        for path in self.files:
            nodes = self.project.modules[path].nodes
            for node in nodes:
                if node[0] == "a":
                    found += [(path, nodes[n]) for n in node[1] if nodes[n][0] == "o"
                              and any(k in nodes[n][1] for k in _RUN) and any(k in nodes[n][1] for k in _PATHS)]
                elif node[0] in ("eq", "c"):
                    pairs = [(node[1], node[2]), (node[2], node[1])] if node[0] == "eq" else \
                        [(node[1], n) for n in node[2][:1]]
                    for named, other in pairs:
                        names = [nodes[named][2]] if nodes[named][0] == "." else []
                        if node[0] == "c" and names and nodes[nodes[named][1]][0] == ".":
                            names.append(nodes[nodes[named][1]][2])  # route.pattern.exec(path)
                        if names and names[-1] in _PATHS and (asked := self.asks(path, other)) \
                                and asked[0] == "path":
                            cuts[names[-1]].add(asked[1])
        for path, node in found:
            name = next(k for k in _PATHS if k in node[1])
            own, _ = self._handlers(path, node[1][next(k for k in _RUN if k in node[1])])
            asked = self._pattern(path, node[1][name], "") or [
                f for f, u in self.functions(path, node[1][name]) for back in self.project.unit((f, u))["returns"]
                if (call := self.project.node(f, back))[0] == "c" and call[2]
                for f in self._pattern(f, call[2][0], "") or ()] or [
                    Asked(url=t) for t in self._listed(path, node[1][name]) if t.startswith("/")]
            methods = [m.upper() for k in ("method", "methods", "verb") if k in node[1]
                       for m in self._listed(path, node[1][k])]
            if not own or not asked or any(m.lower() not in VERBS | {"all", "any", "*"} for m in methods):
                continue
            line = self.project.unit(own[-1])["line"] if own[-1][0] == path else None
            cut = cuts[name].copy().pop() if len(cuts[name]) == 1 else ""
            for one in asked:
                url = (cut + one.url) if one.url else cut + one.prefix.rstrip("/") + "/" + REST
                for method in methods or [ANY]:
                    route = TsRoute(method if method not in ("ALL", "*") else ANY, url, BY_HAND, path,
                                    line or self._line_of(path, node), Place(*own[-1]))
                    if len(cuts[name]) != 1:
                        route.unknown.append("没有找到用它比对路径的地方，路径可能不完整")
                    self.routes.append(route)

    def _line_of(self, path: str, wanted: list) -> int:
        """The line of the constant an object is part of."""
        return next((d["line"] for d in self.project.modules[path].definitions if "value" in d and any(
            self.project.modules[p].nodes[part] is wanted for p, n in self.project.origins(path, d["value"])
            if (listed := self.project.node(p, n))[0] == "a" and p == path for part in listed[1])), 1)

    def _run_in(self, path: str, region: Region) -> list[Unit]:
        return [f for number, line, via, _ in self.project.modules[path].units[region.unit]["uses"]
                if via == "call" and region.start <= line <= region.end
                and self.project.node(path, number)[0] == "c"
                for f in self.functions(path, self.project.node(path, number)[1])]

    def _server(self, path: str, unit: int) -> str:
        made = self.project.modules[path].units[self.home(path, unit)]
        if made["def"] is not None and "." in (name := self.project.definition((path, made["def"]))["name"]):
            for number, d in enumerate(self.project.modules[path].definitions):
                if d["name"] == name.rpartition(".")[0] and d["type"] == "class" and any(
                        "DurableObject" in v.name for of in (*d.get("bases", ()), *d.get("promised", ()))
                        for v in self.project.eval(path, of) if v.kind == "ext"):
                    return "Durable Object"
        return BY_HAND

    def _ahead(self, place: Place, line: int, depth: int = 0) -> Iterator[tuple[Place, int, str]]:
        """What runs before a function comes to some lines of it: the
        lines ahead, and the same for the functions calling it. One that
        is only made or handed over somewhere, as to ``createServer``,
        runs later: what is ahead of that place, like the start of the
        server, is not part of a request."""
        path, unit = place.path, place.unit
        yield Place(path, unit, 0, place.start - 1, place.asked, True), line, path
        above, made = sorted(self.callers.get((path, unit), ())), self.project.unit((path, unit))
        if made["def"] is None and made["parent"]:
            # Others call what runs it as well: only its own lines are ahead.
            through = [at for at in above if ((path, unit), *at) in self.handed_to]
            for p, u, at in through:
                yield Place(p, u, 0, at - 1, place.asked, True), at, p
                while (inner := self.project.unit((p, u)))["def"] is None and inner["parent"] and self._at_once(p, u):
                    u, at = inner["parent"], inner["line"]
                    yield Place(p, u, 0, at - 1, place.asked, True), at, p
            above = [at for at in above if at not in through]
            if not above and self._at_once(path, unit):
                above = [(path, made["parent"], made["line"])]
        for path, unit, at in above if depth < 8 else ():
            if (path, unit) != (place.path, place.unit) and self.fits(place.asked, path, unit, at):
                yield from self._ahead(Place(path, unit, at, at, place.asked), at, depth + 1)

    def _at_once(self, path: str, unit: int, seen: frozenset = frozenset()) -> bool:
        """Whether an unnamed function runs where it is written, as in
        ``guarded(env, () => routes(request))``."""
        nodes, wanted = self.project.modules[path].nodes, ["f", unit]
        for number, _, via, called in self.project.unit((path, self.project.unit((path, unit))["parent"]))["uses"]:
            node = nodes[number]
            if via != "call" or node[0] not in ("c", "new"):
                continue
            if nodes[node[1]] == wanted:
                return True
            for index, part in enumerate(node[2]):
                if nodes[part] == wanted:
                    units = self.functions(path, node[1])
                    return any(self._runs(u, index, seen) for u in units) if units else called in AT_ONCE
        return False

    def _runs(self, unit: Unit, index: int, seen: frozenset = frozenset()) -> bool:
        """Whether a function calls what it is given itself. ``seen`` are
        those asked about on the way here: some call themselves."""
        path, made = unit[0], self.project.unit(unit)
        if index >= len(made["params"]) or (unit, index) in seen or len(seen) > 4:
            return False
        seen |= {(unit, index)}
        module, wanted = self.project.modules[path], ["v", made["params"][index]]
        nodes = module.nodes
        inner = [u for i, u in enumerate(module.units) if u["parent"] == unit[1] and u["def"] is None
                 and u["kind"] == "function" and self._at_once(path, i, seen)]
        for number, _, via, called in (use for u in (made, *inner) for use in u["uses"]):
            node = nodes[number]
            if via != "call" or node[0] not in ("c", "new"):
                continue
            if nodes[node[1]] == wanted:
                return True
            for at, part in enumerate(node[2]):
                if nodes[part] == wanted:
                    units = self.functions(path, node[1])
                    if any(self._runs(u, at, seen) for u in units) if units else called in AT_ONCE:
                        return True
        return False

    # --- frameworks -----------------------------------------------------------

    def _site(self, path: str, number: int) -> list[tuple[tuple, str, str]]:
        """The apps or routers an expression may be: where each is made,
        its framework, and the path put in front on the way."""
        given = self._parameter(path, number)
        return [found for value in self.project.eval(path, number)
                if value.kind == "ext" and value.index >= 0
                for found in self._made(value, given)] or (
                    [(given, "Fastify", "")] if given in self.plugins else [])

    def _made(self, value: Value, given: tuple | None) -> list[tuple[tuple, str, str]]:
        if frame := _APPS.get(value.name) or _ROUTERS.get(value.name):
            node, own = self.project.node(value.path, value.index), ""
            for part in node[2] if node[0] in ("c", "new") else ():
                options = self.project.node(value.path, part)
                if options[0] == "o":
                    own = next((self.tables.text(value.path, options[1][k])
                                for k in ("prefix", "basePath", "base") if k in options[1]), "")
            # A type stands for a parameter: the function is given an app.
            return [(given if node[0] == "of" and given else value.key, frame, own)]
        if value.key not in self._sites:
            self._sites[value.key] = found = []
            node = self.project.node(value.path, value.index)
            called = self.project.node(value.path, node[1]) if node[0] == "c" else [""]
            for site, frame, front in self._site(value.path, called[1]) if called[0] == "." else ():
                if called[2] in ("basePath", "prefix") and node[2]:
                    front = joined(front, self.tables.text(value.path, node[2][0]))
                found.append((site, frame, front))
        return self._sites[value.key]

    def _parameter(self, path: str, number: int) -> tuple | None:
        node = self.project.node(path, number)
        if node[0] == "v" and self.project.modules[path].variables[node[1]][3]:
            return path, node[1], "given"
        return None

    def _handlers(self, path: str, number: int, depth: int = 0) -> tuple[list[Unit], list[Unit]]:
        """The functions answering, of what a route is given, and those
        that a wrapper of the project puts around them."""
        own, around = [], []
        for at, n in self.project.origins(path, number):
            node = self.project.node(at, n)
            if node[0] == "a":
                for part in node[1]:
                    found = self._handlers(at, part, depth + 1) if depth < 4 else ([], [])
                    own, around = own + found[0], around + found[1]
            elif node[0] == "c":
                called = self.project.node(at, node[1])
                if called[0] == "." and called[2] == "bind":
                    own += self.functions(at, called[1])
                    continue
                inner = [f for part in node[2] for f in (
                    self._handlers(at, part, depth + 1)[0] if depth < 4 else ())]
                made = self.functions(at, n)
                own, around = own + (inner or made), around + (made if inner else [])
            else:
                own += self.functions(at, n)
        return own, around

    def _frameworks(self) -> None:
        # site -> [(site above, path in front)], and what is declared on it
        mounts: dict[tuple, list[tuple[tuple, str]]] = defaultdict(list)
        declared: list[tuple[tuple, TsRoute]] = []
        self._find_plugins()
        for path in self.files:
            module = self.project.modules[path]
            for unit in module.units:
                for number, line, via, called in unit["uses"]:
                    node = module.nodes[number]
                    if via != "call" or node[0] != "c":
                        continue
                    for index, part in enumerate(node[2]):  # register(app)
                        for site, *_ in self._site(path, part):
                            for f, u in self.functions(path, node[1]):
                                given = self.project.unit((f, u))["params"]
                                if index < len(given):
                                    mounts[f, given[index], "given"].append((site, ""))
                    callee = module.nodes[node[1]]
                    if callee[0] != "." or not node[2] and called not in VERBS:
                        continue
                    for site, frame, front in self._site(path, callee[1]):
                        self._declared(path, line, node, callee, called, site, frame, front,
                                       mounts, declared)
        for site, route in declared:
            fronts = list(self._fronts(site, mounts))
            is_app = self._is_app(site)
            for front in fronts or [""]:
                url = joined(front, self.prefixes.get(site, ""), route.url)
                one = TsRoute(**{**route.__dict__, "url": url,
                                 "around": list(route.around), "unknown": list(route.unknown)})
                if not fronts and not is_app:
                    one.unknown.append("没有找到它挂在哪里，路径可能不完整")
                self.routes.append(one)

    def _find_plugins(self) -> None:
        """What functions are given to ``register`` of Fastify: plugins may
        register others."""
        calls = [(path, node) for path in self.files for unit in self.project.modules[path].units
                 for number, _, via, called in unit["uses"] if called == "register" and via == "call"
                 and (node := self.project.node(path, number))[0] == "c" and node[2]]
        before = -1
        while before != len(self.plugins):
            before = len(self.plugins)
            for path, node in calls:
                callee = self.project.node(path, node[1])
                if callee[0] == "." and any(frame == "Fastify" for _, frame, _ in self._site(path, callee[1])):
                    self.plugins |= {(f, params[0], "given") for f, u in self.functions(path, node[2][0])
                                     if (params := self.project.unit((f, u))["params"])}

    def _is_app(self, site: tuple) -> bool:
        if len(site) == 3:
            return False
        return any(v.key == site and v.name in _APPS for v in self.project.eval(*site))

    def _fronts(self, site: tuple, mounts: dict, seen: tuple = ()) -> Iterator[str]:
        for above, front in dict.fromkeys(mounts.get(site, ())):
            if above in seen or above == site or len(seen) > 8:
                continue
            higher = list(self._fronts(above, mounts, (*seen, site)))
            for one in higher or [""]:
                yield joined(one, front)

    def _declared(self, path: str, line: int, node: list, callee: list, called: str, site: tuple,
                  frame: str, front: str, mounts: dict, declared: list) -> None:
        given = node[2]
        if called == "prefix" and frame == "Koa":
            self.prefixes[site] = self.tables.text(path, given[0])
        if called in ("route", "use", "register", "mount"):
            # A path or none, then routers; in Fastify plugins and a prefix.
            texts = [self.tables.texts(path, given[0])] if self.project.node(
                path, given[0])[0] in ("s", "t", "+", "a", "d", "v", ".", "i") and not self._routers(
                    path, given[0]) and not self.functions(path, given[0]) else [[""]]
            prefix = texts[0][0].replace(HOLE, DYNAMIC) if len(texts[0]) == 1 else DYNAMIC
            if called == "register" and len(given) > 1:
                for at, n in self.project.origins(path, given[1]):
                    options = self.project.node(at, n)
                    if options[0] == "o" and "prefix" in options[1]:
                        prefix = self.tables.text(at, options[1]["prefix"])
            for part in given:
                for other in self._routers(path, part):
                    if other != site:
                        mounts[other].append((site, joined(front, prefix)))
                if called == "register":
                    for f, u in self.functions(path, part):
                        if params := self.project.unit((f, u))["params"]:
                            mounts[f, params[0], "given"].append((site, joined(front, prefix)))
            if called == "route" and (whole := self.project.node(path, given[0]))[0] == "o":
                methods = self._listed(path, whole[1].get("method"))
                urls = self._listed(path, whole[1].get("url", whole[1].get("path")))
                handler = whole[1].get("handler")
                for method in methods:
                    for url in urls:
                        self._declare(path, line, method.upper(), url, [handler] if handler else [],
                                      site, frame, front, declared)
            return
        if called not in VERBS | {"all", "on", "del", "openapi"}:
            return
        base = self.project.node(path, callee[1])
        chained = base
        while chained[0] == "c" and (up := self.project.node(path, chained[1]))[0] == ".":
            if up[2] == "route" and frame == "Express":  # router.route("/x").get(...)
                for url in self._listed(path, chained[2][0]):
                    self._declare(path, line, called.upper() if called != "all" else ANY, url, given,
                                  site, frame, front, declared)
                return
            chained = self.project.node(path, up[1])
        if len(given) < 2:
            return
        if called == "openapi":  # a route described with zod
            for at, n in self.project.origins(path, given[0]):
                made = self.project.node(at, n)
                about = self.project.node(at, made[2][0]) if made[0] == "c" and made[2] else ["", {}]
                if about[0] == "o" and {"method", "path"} <= about[1].keys():
                    self._declare(path, line, self.tables.text(at, about[1]["method"]).upper(),
                                  self.tables.text(at, about[1]["path"]), given[1:], site, frame, front,
                                  declared)
            return
        methods = [ANY] if called == "all" else ["DELETE"] if called == "del" else \
            [m.upper() for m in self._listed(path, given[0])] if called == "on" else [called.upper()]
        rest = given[1:] if called == "on" else given
        urls = self._listed(path, rest[0])
        if frame == "Koa" and len(rest) > 2 and self.project.node(path, rest[1])[0] in ("s", "a"):
            urls, rest = self._listed(path, rest[1]), rest[1:]  # a name in front
        for method in methods:
            for url in urls:
                self._declare(path, line, method, url, rest[1:], site, frame, front, declared)

    def _listed(self, path: str, number: int | None) -> list[str]:
        if number is None:
            return []
        parts = self._elements(path, number) or [(path, number)]
        found = []
        for at, n in parts:
            node = self.project.node(at, n)
            found += [str(node[1])] if node[0] == "k" and node[1:] else [
                t.replace(HOLE, DYNAMIC) for t in self.tables.texts(at, n)]
        return found

    def _routers(self, path: str, number: int) -> list[tuple]:
        """Where the routers an expression may be are made. What each has
        in front itself is already in what is declared on it."""
        node = self.project.node(path, number)
        if node[0] == "c" and (called := self.project.node(path, node[1]))[0] == "." \
                and called[2] in ("routes", "middleware"):
            number = called[1]
        return list(dict.fromkeys(site for site, *_ in self._site(path, number)))

    def _declare(self, path: str, line: int, method: str, url: str, given: list[int], site: tuple,
                 frame: str, front: str, declared: list) -> None:
        found = [self._handlers(path, part) for part in given]
        # Options may stand between: the last function answers.
        last = max((i for i, (own, _) in enumerate(found) if own), default=None)
        route = TsRoute(method, joined(front, url), frame, path, line, None)
        if given and last is not None and last < len(given) - 1 and frame != "Fastify" \
                and self.project.node(path, given[-1])[0] != "o":
            last = None  # what answers is not known
        for index, (own, around) in enumerate(found):
            for f, u in own[:-1] + around if index == last else own + around:
                route.around.append((Place(f, u), line, path, MIDDLEWARE))
            if index == last:
                route.handler = Place(*own[-1])
        declared.append((site, route))

    # --- NestJS

    def _marks(self, path: str, numbers: Iterable[int]) -> Iterator[tuple[str, list[int], int]]:
        """Decorators of NestJS: name, arguments, node."""
        for number in numbers:
            node = self.project.node(path, number)
            for value in self.project.eval(path, node[1]) if node[0] == "c" else ():
                if value.kind == "ext" and (m := _NEST_RE.match(value.name)):
                    yield m[1], node[2], number

    def _setting(self, path: str, given: list[int], *names: str) -> list[str]:
        """A text given alone or in an object."""
        for part in given[:1]:
            node = self.project.node(path, part)
            if node[0] == "o":
                return next((self._listed(path, node[1][n]) for n in names if n in node[1]), [""])
            return self._listed(path, part)
        return [""]

    def _nest(self) -> None:
        prefixes = {self.tables.text(path, node[2][0]) for path in self.files
                    for node in self.project.modules[path].nodes if node[0] == "c" and node[2]
                    and self.project.node(path, node[1])[0::2] == [".", "setGlobalPrefix"]}
        prefix = prefixes.pop() if len(prefixes) == 1 else DYNAMIC if prefixes else ""
        for path in self.files:
            module = self.project.modules[path]
            for number, made in enumerate(module.definitions):
                if made["type"] != "class":
                    continue
                own = {name: given for name, given, _ in self._marks(path, made.get("marks", ()))}
                fronts = self._setting(path, own["Controller"], "path") if "Controller" in own else None
                queue = self._setting(path, own["Processor"], "name")[0] if "Processor" in own else None
                outer = list(self._guards(path, made.get("marks", ())))
                for name, method in made.get("members", {}).items():
                    self._nest_method(path, method, prefix, fronts, queue, outer, name)

    def _guards(self, path: str, marks: Iterable[int]) -> Iterator[tuple[Place, int, str, str]]:
        for name, given, number in self._marks(path, marks):
            for part in given if name in ("UseGuards", "UseInterceptors") else ():
                for value in self.project.eval(path, part):
                    if value.kind in ("def", "inst"):
                        for found in self.project.member(value, "canActivate" if name == "UseGuards"
                                                         else "intercept"):
                            if unit := self.unit(found):
                                yield Place(*unit), self.project.node(path, number)[3], path, MIDDLEWARE

    def _nest_method(self, path: str, method: int, prefix: str, fronts: list[str] | None,
                     queue: str | None, outer: list, name: str) -> None:
        made = self.project.definition((path, method))
        place = Place(path, made["unit"]) if made["unit"] is not None else None
        for mark, given, number in self._marks(path, made.get("marks", ())):
            line = self.project.node(path, number)[3]
            if fronts is not None and (mark.lower() in VERBS or mark == "All"):
                for front in fronts:
                    for url in self._setting(path, given, "path"):
                        self.routes.append(TsRoute(
                            ANY if mark == "All" else mark.upper(), joined(prefix, front, url), "NestJS",
                            path, line, place, around=[*outer, *self._guards(path, made["marks"])]))
            elif mark in ("Cron", "Interval", "Timeout") and given:
                when = self._written(path, given[-1 if mark != "Cron" else 0])
                self._start(SCHEDULE, made["name"], "NestJS", path, line, place,
                            f"每 {when} 毫秒" if mark == "Interval" else when)
            elif mark in ("MessagePattern", "EventPattern") and given:
                self._start(MESSAGE, self._written(path, given[0]), "NestJS", path, line, place, "")
            elif mark == "Process" and queue is not None:
                self._start(TASK, made["name"], "NestJS", path, line, place, f"队列 {queue}")
        if queue is not None and name == "process":
            self._start(TASK, made["name"], "NestJS", path, made["line"], place, f"队列 {queue}")

    def _written(self, path: str, number: int) -> str:
        """An argument as it stands in the source, more or less."""
        node = self.project.node(path, number)
        if node[0] == "." and self.tables.text(path, number) == DYNAMIC:
            return f"{self._written(path, node[1]).rpartition('.')[2]}.{node[2]}"
        if node[0] == "i":
            return node[2]
        if node[0] == "o":
            return "{" + ", ".join(f"{k}: {self._written(path, n)}" for k, n in node[1].items()) + "}"
        return self.tables.text(path, number)

    def _start(self, kind: str, name: str, framework: str, path: str, line: int, place: Place | None,
               trigger: str) -> None:
        self.routes.append(TsRoute(LABELS[kind], name, framework, path, line, place, kind, trigger))

    # --- Next.js: the place of a file is the path

    def _next(self) -> None:
        for path in self.files:
            exports = self.project.modules[path].exports
            if m := _ROUTE_FILE_RE.search(path):
                url = _next_url(m[1] or "")
                for name, number in exports.items():
                    if name.lower() in VERBS and name.isupper():
                        self._next_route(path, number, name, url)
            elif (m := _API_FILE_RE.search(path)) and "default" in exports:
                url = _next_url(re.sub(r"(?:^|/)index$", "", m[1]))
                own, _ = self._handlers(path, exports["default"])
                methods = {}
                for f, u in own[-1:]:
                    for region in self.regions(f, u):
                        for asked in region.facts or ():
                            if asked.method and self._answers(f, region):
                                methods.setdefault(asked.method, (f, u, region))
                if not methods:
                    self._next_route(path, exports["default"], ANY, url)
                for method, (f, u, region) in methods.items():
                    place = Place(f, u, region.start, region.end, Asked(method))
                    self.routes.append(TsRoute(method, url, "Next.js", f, region.line, place, around=[
                        (Place(f, u, 0, region.start - 1, Asked(method), True), region.line, f, BEFORE)]))

    def _next_route(self, path: str, number: int, method: str, url: str) -> None:
        own, around = self._handlers(path, number)
        where = [self.project.unit(unit)["line"] for unit in own if unit[0] == path]
        line = where[-1] if where else next((d["line"] for d in self.project.modules[path].definitions
                                             if d["name"] in (method, "default")), 1)
        self.routes.append(TsRoute(method, url, "Next.js", path, line, Place(*own[-1]) if own else None,
                                   around=[(Place(*u), line, path, MIDDLEWARE) for u in own[:-1] + around]))

    # --- what else starts code

    def _workers(self) -> None:
        """``export default { scheduled, queue }`` of Cloudflare Workers."""
        mains: dict[str, tuple[list, list]] = {}
        for path in self.files:  # one whose settings are not there
            if whole := self.project.exported(path, "default"):
                for value in self.project.eval(*whole):
                    if value.kind == "obj" and "fetch" in self.project.node(value.path, value.index)[1]:
                        mains[path] = [], []
        for path, text in self.settings.items():
            if not re.search(r"(?:^|/)wrangler\.", path):
                continue
            home = path.rpartition("/")[0]
            if ".toml" in path:
                main = re.search(r'^\s*main\s*=\s*"([^"]+)"', text, re.M)
                main = main[1] if main else None
                crons = [c for m in re.finditer(r"^\s*crons\s*=\s*\[(.*?)\]", text, re.M | re.S)
                         for c in re.findall(r'"([^"]+)"', m[1])]
                queues = [m[1] for m in re.finditer(
                    r'^\s*\[\[queues\.consumers\]\][^\[]*?queue\s*=\s*"([^"]+)"', text, re.M | re.S)]
            else:
                config = read_config(text)
                main = config.get("main")
                crons = (config.get("triggers") or {}).get("crons") or []
                queues = [q.get("queue", "") for q in (config.get("queues") or {}).get("consumers") or ()]
            target = self.project.places.at(f"{home}/{main.removeprefix('./')}" if home else
                                            main.removeprefix("./")) if isinstance(main, str) else None
            if target in self.project.modules:
                for known, new in zip(mains.setdefault(target, ([], [])), (crons, queues)):
                    known += [one for one in new if one not in known]
        for target, (crons, queues) in mains.items():
            whole = self.project.exported(target, "default")
            for value in self.project.eval(*whole) if whole else ():
                for name, kind, trigger in (("scheduled", SCHEDULE, "、".join(crons)),
                                            ("queue", MESSAGE, "队列 " + "、".join(queues) if queues else ""),
                                            ("email", MESSAGE, "收到邮件")):
                    for unit in sorted({u for v in self.project.member(value, name) if (u := self.unit(v))}):
                        self._start(kind, f"{target}:{name}", "Cloudflare Workers", unit[0],
                                    self.project.unit(unit)["line"], Place(*unit), trigger)

    def _jobs(self) -> None:
        """node-cron, node-schedule and cron; the workers of BullMQ; what
        ``setInterval`` runs."""
        for path in self.files:
            module = self.project.modules[path]
            for unit in module.units:
                for number, line, via, _ in unit["uses"]:
                    node = module.nodes[number]
                    if via != "call" or node[0] not in ("c", "new") or len(node[2]) < 2:
                        continue
                    for value in self.project.eval(path, node[1]):
                        name = value.name if value.kind == "ext" else ""
                        if name in (":setInterval", ":window.setInterval", ":globalThis.setInterval"):
                            self.repeated += [TsRoute(
                                LABELS[SCHEDULE], self.name(*own), "setInterval", path, line, Place(*own), SCHEDULE,
                                _interval(self.tables.text(path, node[2][1])))
                                for own in self.functions(path, node[2][0])]
                            continue
                        kind = SCHEDULE if re.fullmatch(
                            r"node-cron\.(?:default\.)?schedule|node-schedule\.(?:default\.)?scheduleJob"
                            r"|cron\.CronJob|croner\.(?:Cron|default)", name) else TASK if re.fullmatch(
                                r"bullmq\.Worker", name) else None
                        if kind is None:
                            continue
                        own = [u for part in node[2][1:] for u in self._handlers(path, part)[0]]
                        first = self.tables.text(path, node[2][0])
                        self._start(kind, self.name(*own[0]) if own else first,
                                    name.partition(".")[0], path, line,
                                    Place(*own[0]) if own else None,
                                    first if kind == SCHEDULE else f"队列 {first}")

    def _commands(self) -> None:
        """Files that a script of package.json runs."""
        started = {r.path for r in self.routes}
        for path in sorted(self.project.places.run() & set(self.files) - started):
            self._start(COMMAND, path, "package.json", path, 1, Place(path, 0), "")

    def name(self, path: str, unit: int) -> str:
        made = self.project.modules[path].units[unit]
        if made["def"] is not None:
            return self.project.definition((path, made["def"]))["name"]
        if unit == 0:
            return path.rpartition("/")[2]
        home = self.home(path, unit)
        return "（匿名函数）" if home == 0 or home == unit else self.name(path, home) + ".（匿名函数）"


def _interval(text: str) -> str:
    """Milliseconds as they are said."""
    if not text.isdecimal() or not int(text):
        return "setInterval，间隔要运行时才知道"
    size, unit = next((size, unit) for size, unit in (
        (86400000, "天"), (3600000, "小时"), (60000, "分钟"), (1000, "秒"), (1, "毫秒")) if int(text) % size == 0)
    return f"每 {int(text) // size} {unit}"


def _next_url(place: str) -> str:
    parts = [p for p in place.split("/") if p and not re.fullmatch(r"\([^)]*\)|@.*", p)]
    return joined("/".join(re.sub(r"\[\[?\.\.\.(\w+)\]?\]", r"{\1:path}", p) if "..." in p else
                           re.sub(r"\[(\w+)\]", r"{\1}", p) for p in parts))
