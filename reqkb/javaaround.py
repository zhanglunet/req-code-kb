"""What Spring runs around the code of a Java project without a call that
says so: interceptors and filters before a request, what makes the values of
an endpoint's parameters, and aspects around a method.

Only what is registered in a way that can be read counts. A pointcut or a
condition that is not understood matches nothing: rather nothing than a
table that is not used.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import NamedTuple

from .javaproject import _BOXED, _PLAIN, JavaProject, JType, Target, is_test_file
from .sqltables import HOLE

_INTERCEPTS = ("preHandle", "postHandle", "afterCompletion")
_FILTERS = ("doFilter", "doFilterInternal")
_INTO_CHAIN = {"addFilterBefore", "addFilterAfter", "addFilterAt", "addFilter"}  # of Spring Security
_ADVICE = {"Before", "After", "Around", "AfterReturning", "AfterThrowing"}
_APPS = {"SpringBootApplication", "EnableAutoConfiguration"}
_SET_UP = _APPS | {"SpringBootConfiguration", "AutoConfiguration", "EnableWebMvc", "EnableWebSecurity"}


class Hook(NamedTuple):
    """Methods that run for each request to certain paths."""

    targets: tuple[Target, ...]
    only: tuple[str, ...]  # patterns; every path without one
    never: tuple[str, ...]
    home: str  # the file that registers it
    how: str = ""


class Resolver(NamedTuple):
    """Makes the value of parameters of some classes, or with some annotation."""

    targets: tuple[Target, ...]
    types: frozenset[str]
    below: bool  # also of the classes below
    marks: frozenset[str]
    home: str


class _Chain(NamedTuple):
    """One of Spring Security. A request goes through the first that is for
    its path. Of two in the same order, or in one that cannot be read, one
    for certain paths is taken to come before one for all."""

    only: tuple[str, ...]
    filters: list[JType]
    home: str
    order: int | None  # None if not readable

    def after(self, other: _Chain) -> bool:
        if None not in (self.order, other.order) and self.order != other.order:
            return self.order > other.order
        return bool(other.only) and not self.only


class Advice(NamedTuple):
    target: Target
    fits: Callable[[Target], bool | None]


class Around:
    def __init__(self, project: JavaProject) -> None:
        self.project = project
        self.apps = list(self._apps())
        self.registered: set[str] = set()  # filters

    # --- which program a file belongs to ---------------------------------------------

    def _apps(self) -> Iterator[list[str]]:
        """For each program in the repository, the packages it looks for beans in."""
        project = self.project
        for key, made in project.types.items():
            path = project.paths[key]
            listed = project.annotations(made["annotations"])
            if is_test_file(path) or not listed.keys() & _APPS:
                continue
            own = project.modules[path].package
            found = [text for word, names in (("SpringBootApplication", ("scanBasePackages",)),
                                              ("ComponentScan", ("value", "basePackages")))
                     for name in names if name in listed.get(word, {})
                     for text in project.texts(path, listed[word][name], JType(key)) if HOLE not in text and "$" not in text]
            yield found or [own]

    def _covers(self, app: list[str], path: str) -> int:
        """How closely; 0 if not."""
        package = self.project.modules[path].package + "."
        return max((len(one) + 1 for one in app if package.startswith(one.rstrip(".*") + ".") or not one), default=0)

    def together(self, one: str, other: str) -> bool:
        """Whether what one file registers is there for the code of another.
        A repository may hold several programs."""
        by = [(self._covers(app, other), app) for app in self.apps]
        best = max((n for n, _ in by), default=0)
        if not best or not any(self._covers(app, one) for app in self.apps):
            # No program names it: a part that each program brings in by itself.
            return bool(self.apps) or one.partition("/src/")[0] == other.partition("/src/")[0]
        return any(self._covers(app, one) for n, app in by if n == best)

    # --- requests --------------------------------------------------------------------

    def hooks(self) -> list[Hook]:
        found: list[Hook] = []
        chains: list[_Chain] = []
        project = self.project
        for key, made in project.types.items():
            path = project.paths[key]
            if is_test_file(path) or made["kind"] != "class":
                continue
            on = JType(key, exact=True)
            for number in made["methods"]:
                method = project.method(path, number)
                calls = [(n, node) for n in method["uses"] if (node := project.node(path, n))[0] in ("c", "new")]
                if method["name"] == "addInterceptors" and self._is_set_up(key):
                    found += self._interceptors(path, on, calls)
                found += self._registered(path, on, method, calls)
                if any(p[0] and p[0][0].rpartition(".")[2] == "HttpSecurity" for p in method["params"]):
                    chains.append(self._chain(path, on, calls, self._order(path, method, made)))
            if not project.is_abstract(key) and self._is_filter(on):
                listed = project.annotations(made["annotations"])
                if (given := listed.get("WebFilter")) is not None:
                    value = given.get("urlPatterns", given.get("value"))
                    self._add(found, on, _FILTERS, self._servlet(
                        self._only(path, [value], on) if value is not None else ()), (), path)
                elif listed.keys() & {"Component", "Service"}:
                    self._add(found, on, _FILTERS, (), (), path, "bean")
        # Spring Boot runs each filter that is a bean, for all paths, unless
        # it is registered another way; also one that is in a chain too.
        found = [hook for hook in found if hook.how != "bean" or hook.targets[0].on.name not in self.registered]
        for chain in chains:
            others = tuple(p for other in chains if chain.after(other) and self.together(other.home, chain.home)
                           for p in other.only or ("/**",))
            for one in chain.filters:
                self._add(found, one, _FILTERS, chain.only, others, chain.home)
        return list(dict.fromkeys(found))

    def _is_set_up(self, key: str) -> bool:
        """Whether Spring makes the class, or one below, and so asks it."""
        project = self.project
        return any(project.is_bean(k) or project.annotations(project.types[k]["annotations"]).keys() & _SET_UP
                   for k in (key, *project.concretes(key)))

    def resolvers(self) -> list[Resolver]:
        """Those that addArgumentResolvers adds, with what supportsParameter asks for."""
        project = self.project
        found = []
        for key, made in project.types.items():
            path = project.paths[key]
            if is_test_file(path) or not self._is_set_up(key):
                continue
            on = JType(key, exact=True)
            for number in made["methods"]:
                method = project.method(path, number)
                if method["name"] != "addArgumentResolvers":
                    continue
                for node in (project.node(path, n) for n in method["uses"]):
                    one = project.args(path, node[3][:1], on)[0] if node[0] == "c" and node[2] == "add" and node[3] else None
                    if one is not None and one.ours and (made_by := self._resolver(one, path)):
                        found.append(made_by)
        return found

    def _resolver(self, on: JType, home: str) -> Resolver | None:
        project = self.project
        types: set[str] = set()
        marks: set[str] = set()
        below = False
        for target in project.look_up(on, "supportsParameter", None):
            for node in (project.node(target.path, n) for n in project.of(target)["uses"]):
                if node[0] != "c":
                    continue
                for number in [n for n in (node[1], *node[3]) if n is not None]:
                    if (of := project.node(target.path, number))[0] != "cls":
                        continue
                    type_ = project.type_of(of[1], target.path, project.types[target.owner]["name"])
                    if type_ and node[2] in ("hasParameterAnnotation", "getParameterAnnotation"):
                        marks.add(type_.last.rpartition(":")[2])
                    elif type_ and node[2] in ("equals", "isAssignableFrom"):
                        types.add(type_.name)
                        below |= node[2] == "isAssignableFrom"
        targets = tuple(t for t in project.look_up(on, "resolveArgument", None) if project.of(t)["body"])
        return Resolver(targets, frozenset(types), below, frozenset(marks), home) if targets and (types or marks) else None

    def resolves(self, one: Resolver, handler: Target) -> bool:
        project = self.project
        around = project.types[handler.owner]["name"]
        for type_, _, listed, _ in project.of(handler)["params"]:
            made = project.type_of(type_, handler.path, around)
            fits = not one.types or made is not None and any(
                t.name in one.types for t in (project.lineage(made) if one.below and made.ours else [made]))
            if fits and one.marks <= project.annotations(listed).keys():
                return True
        return False

    def _chain(self, path: str, on: JType, calls: list[tuple[int, list]], order: int | None) -> _Chain:
        """http.securityMatcher("/api/**").addFilterBefore(filter, …)"""
        node = self.project.node
        only: list[str] = []
        filters: list[JType] = []
        for _, call in calls:
            if call[0] != "c":
                continue
            before = node(path, call[1]) if call[1] is not None else ["x"]
            if call[2] in _INTO_CHAIN and call[3] and (one := self._filter(path, call[3][0], on)):
                filters.append(one)
            elif call[2] in ("securityMatcher", "antMatcher", "mvcMatcher", "regexMatcher") and self._is_http(before) \
                    or call[2] in ("antMatchers", "mvcMatchers", "requestMatchers") and before[0] == "c" and (
                        before[2] == "requestMatchers" and not before[3]):
                only += self._only(path, call[3], on) if call[3] and call[2] != "regexMatcher" else ["/<unknown>"]
        return _Chain(tuple(only), filters, path, order)

    def _order(self, path: str, method: dict, made: dict) -> int | None:
        for listed in (method["annotations"], made["annotations"]):
            if (given := self.project.annotations(listed).get("Order")) is not None and "value" in given:
                node = self.project.node(path, given["value"])
                return int(node[2]) if node[0] == "k" and node[2:] and str(node[2]).isdigit() else None
        return 2 ** 31 - 1 if "Bean" in self.project.annotations(method["annotations"]) else 100  # as Spring does

    @staticmethod
    def _is_http(before: list) -> bool:
        """Not AntPathRequestMatcher.antMatcher(…), which is only a value."""
        return not (before[0] == "n" and before[1][:1].isupper() or before[0] == "x")

    def _is_filter(self, on: JType) -> bool:
        return any(t.last in ("Filter", "OncePerRequestFilter", "GenericFilterBean", "OrderedFilter", "HttpFilter",
                              "BasicAuthenticationFilter", "OrderedRequestContextFilter") for t in self.project.external(on))

    def _add(self, found: list[Hook], on: JType | None, names: tuple[str, ...], only: tuple[str, ...],
             never: tuple[str, ...], home: str, how: str = "") -> None:
        if on is None or not on.ours:
            return
        targets = tuple(t for name in names for t in self.project.look_up(on, name, None) if self.project.of(t)["body"])
        if targets:
            found.append(Hook(targets, only, never, home, how))

    def _texts(self, path: str, number: int | None, on: JType) -> tuple[str, ...]:
        found = self.project.texts(path, number, on) if number is not None else []
        return tuple(t for t in found if t and HOLE not in t)

    def _only(self, path: str, numbers: list[int], on: JType) -> list[str]:
        """The paths something is for. One that cannot be read is for no
        path here: without it, it would seem to be for all."""
        return [t for n in numbers for t in self._texts(path, n, on) or ("/<unknown>",)]

    def _interceptors(self, path: str, on: JType, calls: list[tuple[int, list]]) -> Iterator[Hook]:
        """registry.addInterceptor(x).addPathPatterns("/**").excludePathPatterns("/login")"""
        for number, node in calls:
            if node[0] != "c" or node[2] != "addInterceptor" or not node[3]:
                continue
            only: list[str] = []
            never: list[str] = []
            for _, other in calls:
                if other[0] == "c" and other[2] in ("addPathPatterns", "excludePathPatterns"):
                    inner = other[1]
                    while inner is not None and inner != number and self.project.node(path, inner)[0] == "c":
                        inner = self.project.node(path, inner)[1]
                    if inner == number:
                        if other[2] == "addPathPatterns":
                            only += self._only(path, other[3], on)
                        else:  # most paths are not left out, so one not readable changes little
                            never += [t for a in other[3] for t in self._texts(path, a, on)]
            found: list[Hook] = []
            self._add(found, self.project.args(path, node[3][:1], on)[0], _INTERCEPTS, tuple(only), tuple(never), path)
            yield from found

    def _registered(self, path: str, on: JType, method: dict, calls: list[tuple[int, list]]) -> Iterator[Hook]:
        """Filters: a FilterRegistrationBean, or a bean."""
        project = self.project
        found: list[Hook] = []
        given = []
        for _, node in calls:
            if node[0] == "c" and node[2] == "setFilter" and node[3]:
                given.append(node[3][0])
            elif node[0] == "new" and node[1] and node[1][0].rpartition(".")[2] == "FilterRegistrationBean" and node[2]:
                given.append(node[2][0])
        for number in given:
            only = [t for _, node in calls if node[0] == "c" and node[2] in ("addUrlPatterns", "setUrlPatterns")
                    for t in self._only(path, node[3], on)]
            if (one := self._filter(path, number, on)) is not None:
                self.registered.add(one.name)
                if not any(node[0] == "c" and node[2] == "setEnabled" and node[3]
                           and project.node(path, node[3][0])[:3] != ["k", "boolean", "true"] for _, node in calls):
                    self._add(found, one, _FILTERS, self._servlet(only), (), path)
        if "Bean" in project.annotations(method["annotations"]):
            made = project.type_of(method["returns"], path, project.types[on.name]["name"])
            # @Bean Filter login() { return new LoginFilter(); }
            for one in [made] if made and made.ours else project.args(path, method["results"], on):
                if one and one.ours and self._is_filter(one):
                    self._add(found, one, _FILTERS, (), (), path, "bean")
        yield from found

    def _filter(self, path: str, number: int, on: JType) -> JType | None:
        made = self.project.args(path, [number], on)[0]
        return made if made and made.ours and self._is_filter(made) else None

    @staticmethod
    def _servlet(patterns) -> tuple[str, ...]:
        """Those of servlets in the way of Spring: /apps/* is all below /apps."""
        return tuple("/**/" + p if p.startswith("*.") else p + "*" if p.endswith("/*") else p for p in patterns)

    # --- methods ---------------------------------------------------------------------

    def advice(self) -> list[Advice]:
        """The methods of aspects, each with what tells whether it runs for a method."""
        project, found = self.project, []
        for key, made in project.types.items():
            path = project.paths[key]
            if is_test_file(path) or "Aspect" not in project.annotations(made["annotations"]) \
                    or not project.is_bean(key):  # Spring does not run it by itself
                continue
            for number in made["methods"]:
                method = project.method(path, number)
                for name, given in project.annotations(method["annotations"]).items():
                    value = given.get("value", given.get("pointcut"))
                    if name not in _ADVICE or value is None:
                        continue
                    text = project.text(path, value, JType(key))
                    if HOLE not in text:
                        found.append(Advice(Target(path, number, key, JType(key, exact=True)),
                                            self._pointcut(text, key, method)))
        return found

    def _pointcut(self, text: str, key: str, method: dict, depth: int = 0) -> Callable[[Target], bool | None]:
        """True, False, or None where it is not understood."""
        def unknown(_: Target) -> None:
            return None

        parts = _split(text, "||")
        if len(parts) > 1:
            inner = [self._pointcut(p, key, method, depth) for p in parts]
            return lambda target: True if True in (said := [f(target) for f in inner]) else None if None in said else False
        parts = _split(text, "&&")
        if len(parts) > 1:
            inner = [self._pointcut(p, key, method, depth) for p in parts]
            return lambda target: False if False in (said := [f(target) for f in inner]) else None if None in said else True
        text = text.strip()
        if text.startswith("!"):
            one = self._pointcut(text[1:], key, method, depth)
            return lambda target: None if (said := one(target)) is None else not said
        if text.startswith("(") and text.endswith(")"):
            return self._pointcut(text[1:-1], key, method, depth)
        if not (m := re.fullmatch(r"(@?[\w.]+)\s*\((.*)\)", text, re.S)):
            return unknown
        name, inside = m[1], m[2].strip()
        types = {p[1]: p[0][0] for p in method["params"] if p[0]}
        if name in ("@annotation", "@within", "@target"):
            wanted = types.get(inside, inside).rpartition(".")[2]
            if name == "@annotation":
                return lambda target: wanted in self.project.annotations(self.project.of(target)["annotations"])
            return lambda target: wanted in self.project.annotations(self.project.types[target.owner]["annotations"])
        if name == "args":
            return self._args([types.get(p.strip(), p.strip()) for p in inside.split(",")] if inside else [], key)
        if name == "within":
            return lambda target: self._is_type(inside, target)
        if name == "execution":
            return self._execution(inside) or unknown
        if name[0] == "@" or name in ("bean", "this", "target") or depth > 5:
            return unknown
        owner, _, short = name.rpartition(".")
        home = self.project.named(owner, self.project.paths[key], self.project.types[key]["name"]) if owner else key
        for one in self.project.lineage(JType(home)) if ":" in home else ():
            for number in self.project.methods[one.name].get(short, ()) if one.ours else ():
                path = self.project.paths[one.name]
                other = self.project.method(path, number)
                given = self.project.annotations(other["annotations"]).get("Pointcut", {})
                if "value" in given and HOLE not in (said := self.project.text(path, given["value"], JType(one.name))):
                    return self._pointcut(said, one.name, other if other["params"] else method, depth + 1)
        return unknown

    def _args(self, wanted: list[str], key: str) -> Callable[[Target], bool | None]:
        """args(id, ..): what is passed, by its class at run time, which the
        declared one tells only in part."""
        project = self.project

        def one(want: str, param: list, target: Target) -> bool | None:
            if want == "*" or want.rpartition(".")[2] == "Object":
                return True
            made = project.type_of(param[0], target.path, project.types[target.owner]["name"], project.bound(target.on)) \
                if param[0] else None
            if made is None or any(c in want for c in "<>[]+*") or made.dims:
                return None
            last = want.rpartition(".")[2]
            if any(t.last == last for t in (project.lineage(made) if made.ours else [made])):
                return True
            boxed = _BOXED.get(last, last), _BOXED.get(made.last, made.last)
            if boxed[0] == boxed[1]:
                return True
            return False if made.last in _PLAIN and made.last != "Number" else None

        def fits(target: Target) -> bool | None:
            if wanted.count("..") > 1:
                return None
            given = project.of(target)["params"]
            if (pairs := _paired(wanted, given)) is None:
                return False
            said = [one(want, param, target) for want, param in pairs]
            return False if False in said else None if None in said else True
        return fits

    def _execution(self, text: str) -> Callable[[Target], bool | None] | None:
        """public * com.shop..*Service.add*(..)"""
        if not (m := re.fullmatch(r"((?:@\S+\s+)*)(.*?)([^\s()]+)\s*\((.*?)\)(?:\s*throws.*)?", text.strip(), re.S)):
            return None
        marks = [a.strip("@() ").rpartition(".")[2] for a in m[1].split()]
        words = m[2].split()
        owner, _, name = m[3].rpartition(".")
        params = [p.strip() for p in m[4].split(",")] if m[4].strip() else []
        named = re.compile(re.escape(name).replace(r"\*", r"\w*") + r"\Z")
        if not words or any(c in "<>+!&|@" for word in (words[-1], *params) for c in word) or params.count("..") > 1:
            return None

        def fits(target: Target) -> bool:
            made = self.project.of(target)
            given = [p[0] for p in made["params"]]
            if (pairs := _paired(params, given)) is None:
                return False
            if not named.match(made["name"]) or not all(_same_type(a, b) for a, b in [(words[-1], made["returns"]), *pairs]):
                return False
            if "public" in words and self.project.types[target.owner]["kind"] != "interface" and "public" not in made["mods"]:
                return False
            return all(a in self.project.annotations(made["annotations"]) for a in marks) and (
                not owner or self._is_type(owner, target))
        return fits

    def _is_type(self, pattern: str, target: Target) -> bool:
        below = pattern.endswith("+")
        text = re.escape(pattern.rstrip("+")).replace(r"\.\.", r"\.(?:\w+\.)*").replace(r"\*", r"\w*")
        shape = re.compile(text + r"\Z")
        owners = [t.name for t in self.project.lineage(target.on) if t.ours] if below else [target.owner]
        return any(shape.match(f"{self.project.modules[self.project.paths[k]].package}.{self.project.types[k]['name']}")
                   for k in owners)


def _paired(wanted: list[str], given: list) -> list[tuple] | None:
    """Each pattern with its parameter, where ".." is any number of them."""
    if ".." not in wanted:
        return [*zip(wanted, given)] if len(wanted) == len(given) else None
    at = wanted.index("..")
    last = len(wanted) - at - 1
    if len(given) < at + last:
        return None
    return [*zip(wanted[:at], given), *zip(wanted[at + 1:], given[len(given) - last:])]


def _same_type(pattern: str, made: list | None) -> bool:
    """java.lang.String and String are the same here, by the last name."""
    if pattern == "*":
        return True
    pattern = re.sub(r"\s*\.\.\.$", "[]", pattern)
    name, _, dims = pattern.partition("[")
    given = made or ["void", [], 0]
    shape = re.escape(re.split(r"[.$]", name.strip())[-1]).replace(r"\*", r"\w*")
    return bool(re.fullmatch(shape, given[0].rpartition(".")[2])) and dims.count("]") == given[2]


def _split(text: str, by: str) -> list[str]:
    """At a sign or the word for it, outside of brackets."""
    text = re.sub(r"\s+" + {"||": "or", "&&": "and"}[by] + r"\s+", f" {by} ", text)
    parts, depth, at = [""], 0, 0
    while at < len(text):
        depth += (text[at] == "(") - (text[at] == ")")
        if not depth and text.startswith(by, at):
            parts.append("")
            at += 2
            continue
        parts[-1] += text[at]
        at += 1
    return parts


def matches(patterns: tuple[str, ...], url: str) -> bool:
    """Whether a path of an endpoint fits a pattern of Spring: ** is any
    number of parts, * one of them or a piece of it."""
    url = re.sub(r"\{\w+:path\}", "x/x", url)
    url = re.sub(r"\{[^}]*\}|<dynamic>", "x", url)
    for pattern in patterns:
        text = re.sub(r"\{\*\w+\}", "**", pattern)
        text = re.escape(re.sub(r"\{[^}]*\}", "*", text if text.startswith("/") else "/" + text))
        text = text.replace(r"/\*\*", "(?:/.*)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        if re.fullmatch(text, url):
            return True
    return False
