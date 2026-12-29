"""HTTP endpoints of Flask, FastAPI and Django projects.

Each has its method, its whole path with the prefixes of what it is
mounted in, and the function that answers it. A part of the path only
known at run time is ``<dynamic>``; an endpoint whose router is mounted
nowhere the code shows is kept and marked.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cached_property
from typing import NamedTuple

from .branches import skipped
from .interfaces import DYNAMIC
from .sqltables import HOLE
from .values import Key, Project, SourceFile, Value, tail

VERBS = ("get", "post", "put", "patch", "delete", "head", "options", "trace")
ANY = "ANY"
_APPS = {"flask.Flask()", "fastapi.FastAPI()", "starlette.applications.Starlette()"}
_GROUPS = {"flask.Blueprint()", "fastapi.APIRouter()", "fastapi.routing.APIRouter()"}
# Flask-RESTX, its forerunner Flask-RESTPlus, and Flask-RESTful: classes with a
# method for each verb, on an Api or on a namespace of one.
_REST = ("flask_restx", "flask_restplus", "flask_restful")
_APIS = {f"{package}.Api()" for package in _REST}
_NAMESPACES = {f"{package}.{name}()" for package in _REST[:2]
               for name in ("Namespace", "namespace.Namespace", "Api().namespace")}
_GROUPS |= _APIS | _NAMESPACES
_PACKAGES = {"flask", "fastapi", "starlette", *_REST}
# Settings of ``@action`` that are not names of the view.
_ABOUT_ACTIONS = {"actions", "detail", "methods", "url_path", "url_name", "name", "description", "suffix"}
_VIEWSET = {"list": ("get", False), "create": ("post", False), "retrieve": ("get", True),
            "update": ("put", True), "partial_update": ("patch", True),
            "destroy": ("delete", True)}
_MAX_DEPTH = 12
Site = tuple[str, int]  # (path, index of the call that made an app or router)
_PATHS = ("path", "re_path", "url")
_DJANGO_PATHS = {f"django.{module}.{name}" for module in ("urls", "urls.conf", "conf.urls") for name in _PATHS}
# What a call gave the parameters of a function: the expression with its
# file and what was given there in turn, or for ``**names`` a dict of those.
_Given = dict[ast.arg, "tuple[ast.expr, str, _Given] | dict[str, tuple[ast.expr, str, _Given]]"]


class _Item(NamedTuple):
    """An entry of ``urlpatterns``."""

    node: ast.expr  # path(...), i18n_patterns(...) or router.urls
    path: str
    given: _Given  # where a function of the project makes it
    at: Site | None = None  # path and line of the call of that function
    listed: bool = False  # whether it stands in a list there


@dataclass
class Route:
    method: str
    url: str
    framework: str
    handler: Key | None  # None if it is not in the project or unknown
    path: str  # where it is declared
    line: int
    # Other functions running with it: Depends of its routers.
    around: list[tuple[Key, int, str]] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    site: Site | None = None  # what it is declared on, until its path is whole
    kind: str = "http"  # or one of those in entries.py
    trigger: str = ""  # when it runs, or its queue
    before: list[tuple[Key, int, str]] = field(default_factory=list)  # groups of a command
    first: list[Key] = field(default_factory=list)  # what a framework runs before the handler
    home: Key | None = None  # the class it is a view of
    through: list[tuple[Key, int, str]] = field(default_factory=list)  # middleware
    # Those of ``around`` that run only if a method of a framework does.
    hooks: list[tuple[str, tuple[Key, int, str]]] = field(default_factory=list)
    perhaps: list[tuple[Key, int, str]] = field(default_factory=list)  # it is not certain to run them


@dataclass
class _Mount:
    parent: Site
    prefix: str | None  # None if none is given
    dependencies: list[tuple[Key, int, str]]


class _Finder:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.routes: list[Route] = []
        self.mounts: dict[Site, list[_Mount]] = defaultdict(list)
        self.unclear: set[tuple[str, int]] = set()  # declarations not made out
        self._included: set[str] = set()  # files whose urlpatterns another one takes in
        self._listed: dict[str, list[_Item]] = {}
        self._listing: set[tuple[ast.expr, int]] = set()  # being read
        self._naming: set[tuple] = set()  # names being read
        self._growing: dict[str, dict[str, list[tuple[ast.Call, ast.Name]]]] = {}
        self._walked: set[ast.expr] = set()
        self._answering: set[Site] = set()  # routers of Django REST framework
        self.web_in_use = any(file.names.modules & _PACKAGES for path, file in project.files.items()
                              if path not in project.outside)
        # Api(app) can be in any file then, under any name.
        self.rest = any(m.partition(".")[0] in _REST
                        for file in project.files.values() for m in file.names.modules)

    # --- helpers -------------------------------------------------------

    def text(self, node: ast.expr | None, path: str) -> str | None:
        """A text argument; None if there is none."""
        if node is None or isinstance(node, ast.Constant) and node.value is None:
            return None
        found = self.project.texts(node, path)
        return found[0].replace(HOLE, DYNAMIC) if found and len(found) == 1 else DYNAMIC

    def keyword(self, call: ast.Call, name: str) -> ast.expr | None:
        return next((k.value for k in call.keywords if k.arg == name), None)

    def argument(self, call: ast.Call, at: int, name: str) -> ast.expr | None:
        return call.args[at] if len(call.args) > at else self.keyword(call, name)

    def sites(self, node: ast.expr, path: str) -> dict[Site, str]:
        """The apps and routers an expression may be, with their type."""
        found = {}
        for value in self.project.eval(node, path):
            if value.kind == "ext" and value.name in _APPS | _GROUPS and value.path:
                found[value.key] = value.name
            elif value.kind == "instance" and value.path in self.project.files:
                # class ApiRouter(APIRouter), made where it is assigned
                inside, outside = self.project.bases(value.key)
                # The repository may be the framework's own.
                outside = {f"{name}()" for name in outside} | {
                    kind for kind in _APPS | _GROUPS for key in inside
                    if kind.endswith(f".{self.project.qualname(key)}()")}
                if kind := next(iter(sorted(outside & (_APPS | _GROUPS))), None):
                    made, where = self.project.alias(node, path)
                    if isinstance(made, ast.Call):
                        found[where, self.project.files[where].call_index[made]] = kind
        return found

    def functions(self, node: ast.expr | None, path: str) -> list[Key]:
        return sorted(v.key for v in self.project.eval(node, path) if v.kind == "def")

    def dependencies(self, call: ast.Call, path: str) -> list[tuple[Key, int, str]]:
        listed, where = self.keyword(call, "dependencies"), path
        if isinstance(listed, ast.Name):
            listed, where = self.project.alias(listed, path)
        if not isinstance(listed, (ast.List, ast.Tuple)):
            return []
        return [(key, part.lineno, where) for part in listed.elts for key in self._depended(part, where)]

    def _depended(self, node: ast.expr, path: str) -> list[Key]:
        """What ``Depends(x)`` runs, or a function that returns it."""
        node, path = self.project.alias(node, path)
        if not isinstance(node, ast.Call):
            return []
        project = self.project
        if tail(node.func) in ("Depends", "Security"):
            given = self.argument(node, 0, "dependency")
            return sorted({key for value in (project.eval(given, path) if given is not None else ())
                           for key in self._called(value)})
        return sorted({key for value in project.eval(node.func, path) if project.is_function(value)
                       for part in project.files[value.path].returned[project.node(value.key)]
                       if isinstance(part, ast.Call) and tail(part.func) in ("Depends", "Security")
                       for key in self._depended(part, value.path)})

    def _called(self, value: Value) -> list[Key]:
        project = self.project
        if project.is_function(value):
            return [value.key]
        if value.kind != "instance" and not project.is_class(value) or value.path not in project.files:
            return []
        key = project.method(value.key, "__init__" if value.kind == "def" else "__call__")
        return [key] if key else []

    def _of_class(self, handler: Key | None) -> list[tuple[Key, int, str]]:
        """What the class of a handler depends on, where one makes a
        view of it: ``user: User = Depends(get_user)`` in its body."""
        if handler is None:
            return []
        project, file = self.project, self.project.files[handler[0]]
        qualname, _, in_class = file.definitions[handler[1]]
        if not in_class:
            return []
        found, names = [], set()
        for owner in project.bases((file.path, file.top[qualname.rpartition(".")[0]]))[0]:
            for name, pairs in project.class_of(owner).attributes.items():
                if name not in names:
                    names.add(name)
                    found += [(key, given.lineno, owner[0]) for given, _ in pairs if isinstance(given, ast.Call)
                              and tail(given.func) in ("Depends", "Security")
                              for key in self._depended(given, owner[0])]
        return found

    def _of_router(self, call: ast.Call, path: str) -> list[tuple[Key, int, str]]:
        """What a router of the project's own class always depends on:
        ``super().__init__(dependencies=[...])``."""
        project = self.project
        found = []
        for value in project.eval(call, path):
            if value.kind == "instance" and value.path in project.files \
                    and (init := project.method(value.key, "__init__")):
                for part in ast.walk(project.node(init)):
                    if isinstance(part, ast.Call) and tail(part.func) == "__init__":
                        found += self.dependencies(part, init[0])
        return found

    def methods(self, node: ast.expr | None) -> list[str] | None:
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [e.value.upper() if isinstance(e, ast.Constant) and isinstance(e.value, str)
                    else DYNAMIC for e in node.elts]
        return None if node is None else [DYNAMIC]

    # --- Flask and FastAPI ----------------------------------------------

    def web(self, file: SourceFile) -> None:
        if not self._about(file):
            return
        path = file.path
        for _, node, _ in file.definitions:
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
                    self._decorated(node, decorator, file)
        for call in file.calls:
            self._api(call, path)
            if not isinstance(call.func, ast.Attribute):
                continue
            name = call.func.attr
            if name == "add_resource" and call.args:
                self._resource(call, path)
            elif name in ("include_router", "register_blueprint", "mount", "add_namespace"):
                self._mounted(call, name, path)
            elif name in ("add_url_rule", "add_api_route") and call.args:
                if not (sites := self.sites(call.func.value, path)):
                    self.unclear.add((path, call.lineno))
                for site, kind in sites.items():
                    view = self.argument(call, 2, "view_func") if name == "add_url_rule" \
                        else self.argument(call, 1, "endpoint")
                    self._add(site, kind, call, self.argument(call, 0, "rule"), view, path)

    def _about(self, file: SourceFile) -> bool:
        """Whether a file may declare routes: spares looking further."""
        return any(isinstance(c.func, ast.Attribute) and c.func.attr in (
            *VERBS, "route", "api_route", "websocket", "include_router", "register_blueprint",
            "mount", "add_url_rule", "add_api_route", "add_namespace", "add_resource",
            "namespace", "init_app") for c in file.calls) or self.rest

    def _decorated(self, node: ast.AST, call: ast.Call, file: SourceFile) -> None:
        name = call.func.attr
        if name not in (*VERBS, "route", "api_route", "websocket"):
            return
        key = file.path, file.index[node]
        where = self.argument(call, 0, "path") or self.keyword(call, "rule")
        sites = self.sites(call.func.value, file.path)
        if not sites and name in ("route", "api_route") and file.names.modules & _PACKAGES:
            self.unclear.add((file.path, call.lineno))
        elif not sites and name in VERBS and self.web_in_use and isinstance(where, ast.Constant) \
                and str(where.value).startswith("/") and not self.project.eval(call.func.value, file.path):
            self.unclear.add((file.path, call.lineno))  # @router.get("/"), a router made in an unknown way
        for site, kind in sites.items():
            if name in VERBS:
                methods = [name.upper()]
            elif name == "websocket":
                methods = ["WS"]
            elif kind in _APIS | _NAMESPACES:
                if isinstance(node, ast.ClassDef):
                    self._verbs(site, kind, key, call.args or [where], file.path, call)
                continue
            else:
                methods = self.methods(self.keyword(call, "methods")) or ["GET"]
            self._declare(site, kind, methods, where, key, file.path, call)

    def _add(self, site: Site, kind: str, call: ast.Call, where: ast.expr | None,
             view: ast.expr | None, path: str) -> None:
        methods = self.methods(self.keyword(call, "methods"))
        if made := self._view_class(view, path):
            for method, key in self._class_methods(made, methods):
                self._declare(site, kind, [method], where, key, path, call)
            return
        keys = self.functions(view, path)
        self._declare(site, kind, methods or ["GET"], where, keys[0] if len(keys) == 1 else None,
                      path, call)

    def _declare(self, site: Site, kind: str, methods: list[str], where: ast.expr | None,
                 handler: Key | None, path: str, call: ast.Call) -> None:
        own = self.text(where, path) or ""
        for method in dict.fromkeys(methods):
            flask = kind.startswith("flask")
            route = Route(method, own, "Flask" if flask else "FastAPI", handler, path, call.lineno,
                          [*([] if flask else self._of_class(handler)), *self.dependencies(call, path)], site=site)
            self.routes.append(route)

    # Flask-RESTX and Flask-RESTful

    def _verbs(self, site: Site, kind: str, made: Key, places: Iterable[ast.expr | None],
               path: str, call: ast.Call) -> None:
        """A class at one or more paths, with a method for each verb."""
        for where in places:
            for method, key in self._class_methods(made):
                self._declare(site, kind, [method], where, key, path, call)

    def _resource(self, call: ast.Call, path: str) -> None:
        """``api.add_resource(Posts, "/posts", "/all-posts")``"""
        classes = [v.key for v in self.project.eval(call.args[0], path) if self.project.is_class(v)]
        sites = {s: kind for s, kind in self.sites(call.func.value, path).items()
                 if kind in _APIS | _NAMESPACES}
        if sites and len(classes) != 1 or classes and not sites:
            self.unclear.add((path, call.lineno))
        elif sites:
            for site, kind in sites.items():
                self._verbs(site, kind, classes[0], call.args[1:], path, call)

    def _api(self, call: ast.Call, path: str) -> None:
        """What an Api answers for: ``Api(app)``, ``api.init_app(app)``; and
        ``api.namespace("posts")``, which is of that Api from the start."""
        name = tail(call.func)
        if any(v.kind == "ext" and f"{v.name}()" in _APIS for v in self.project.eval(call.func, path)):
            children, parent = self.sites(call, path), self.argument(call, 0, "app")
        elif not isinstance(call.func, ast.Attribute) or name not in ("init_app", "namespace"):
            return
        elif name == "init_app":
            children, parent = self.sites(call.func.value, path), self.argument(call, 0, "app")
        else:
            children, parent = self.sites(call, path), call.func.value
        if parent is None:
            return
        for site, kind in children.items():
            if kind in _APIS | _NAMESPACES:
                self.mounts[site] += [_Mount(above, None, [])
                                      for above in self.sites(parent, path) if above != site]

    def _mounted(self, call: ast.Call, name: str, path: str) -> None:
        child = self.argument(call, 1, "app") if name == "mount" else \
            self.argument(call, 0, {"include_router": "router", "add_namespace": "ns"}.get(name, "blueprint"))
        if child is None:
            return
        prefix = self.text(
            self.argument(call, 0, "path") if name == "mount" else
            self.argument(call, 1, "path") if name == "add_namespace" else
            self.keyword(call, "prefix" if name == "include_router" else "url_prefix"), path)
        parents, children = self.sites(call.func.value, path), self.sites(child, path)
        # Where only the parent is not clear, its routes are found all the same.
        if name != "mount" and not children:
            self.unclear.add((path, call.lineno))
        for parent in parents:
            for site in children:
                if site != parent:
                    self.mounts[site].append(
                        _Mount(parent, prefix, self.dependencies(call, path)))

    def _prefixes(self, site: Site, depth: int = 0,
                  ) -> Iterator[tuple[str, list[tuple[Key, int, str]], bool]]:
        """(prefix, dependencies, whether an app was reached) for each
        way a router is mounted."""
        path, index = site
        call = self.project.files[path].calls[index]
        name = next((v.name for v in self.project.eval(call.func, path) if v.kind == "ext"), "")
        own = self.text(self.keyword(call, "url_prefix") or self.keyword(call, "prefix"), path)
        if f"{name}()" in _NAMESPACES:
            own = self.text(self.keyword(call, "path"), path)
            if own is None and (called := self.text(self.argument(call, 0, "name"), path)):
                own = f"/{called}"
        around = self._of_router(call, path) + self.dependencies(call, path)
        mounts = self.mounts.get(site, ())
        if f"{name}()" in _APPS and not mounts:
            yield "", around, True
            return
        if not mounts or depth > _MAX_DEPTH:
            yield own or "", around, False
            return
        flask = name.startswith("flask")
        for mount in mounts:
            for before, more, reached in self._prefixes(mount.parent, depth + 1):
                # Registering a blueprint replaces its prefix, a router
                # keeps its own behind it.
                here = (own if mount.prefix is None else mount.prefix) or "" if flask \
                    else (mount.prefix or "") + (own or "")
                yield before.rstrip("/") + here if flask else before + here, \
                    [*more, *mount.dependencies, *around], reached

    def finish(self) -> list[Route]:
        """The routes with their whole paths."""
        found = []
        for route in self.routes:
            if route.site is None:
                found.append(route)
                continue
            for prefix, around, reached in self._prefixes(route.site):
                url = prefix.rstrip("/") + "/" + route.url.lstrip("/") if route.url else prefix
                found.append(Route(
                    route.method, url or "/", route.framework, route.handler, route.path,
                    route.line, [*around, *route.around],
                    [] if reached else ["没有找到它挂在哪个应用下，路径可能不全"]))
        return found

    # --- classes as views -------------------------------------------------

    def _as_view(self, node: ast.expr | None, path: str, given: "_Given") -> tuple[ast.Call, str, "_Given"] | None:
        """The call ``View.as_view()``, wrapped in decorators or not,
        and the file it is in."""
        for _ in range(_MAX_DEPTH):
            node, path, given = self._put(node, path, given)
            if isinstance(node, ast.Name):
                node, path = self.project.alias(node, path)
            if not isinstance(node, ast.Call):
                return None
            if isinstance(node.func, ast.Attribute) and node.func.attr == "as_view":
                return node, path, given
            node = node.args[0] if node.args else None
        return None

    def _view_class(self, node: ast.expr | None, path: str, given: "_Given | None" = None) -> Key | None:
        """The class of ``View.as_view()``."""
        if not (found := self._as_view(node, path, given or {})):
            return None
        made, path, _ = self._put(found[0].func.value, *found[1:])
        classes = [v.key for v in self.project.eval(made, path) if self.project.is_class(v)]
        # class DetailView(DetailView): the one of the project comes last
        classes = [key for key in classes if key[0] not in self.project.outside] or classes
        return classes[0] if len(classes) == 1 else None

    def _actions(self, call: ast.Call) -> dict[str, str]:
        """The methods named in ``Posts.as_view({"get": "list"})``."""
        given = self.argument(call, 0, "actions")
        return {k.value: v.value for k, v in zip(given.keys, given.values)
                if isinstance(k, ast.Constant) and isinstance(v, ast.Constant)} \
            if isinstance(given, ast.Dict) else {}

    def _class_methods(self, key: Key, only: Iterable[str] | None = None,
                       actions: dict[str, str] | None = None,
                       settings: tuple[ast.Call | None, str] = (None, "")) -> list[tuple[str, Key]]:
        found = [(verb.upper(), self._bound(key, method, *settings)) for verb in VERBS
                 if (method := self.project.method(key, (actions or {}).get(verb, "" if actions else verb)))]
        if only:
            found = [(verb, method) for verb, method in found if verb in only]
        # Without any of its own the class inherits them, or answers
        # all in one function.
        whole = self.project.method(key, "dispatch_request")
        return found or [(ANY, self._bound(key, whole) if whole else key)]

    # --- Django ------------------------------------------------------------

    def django(self) -> None:
        """Every ``urlpatterns``, from the root or from those that no
        other includes."""
        places = [path for path, file in self.project.files.items()
                  if "urlpatterns" in file.names.module_bindings()]
        roots = [value.path for path, file in self.project.files.items()
                 if "ROOT_URLCONF" in file.names.module_bindings()
                 for text in self.project.texts(ast.Name("ROOT_URLCONF", ast.Load()), path) or ()
                 for value in self.project.lookup(text, path)
                 if value.kind == "module" and (value.path in places or self._patterns(value.path))]
        for path in places:
            for item in self._patterns(path):
                if (view := self.argument(item.node, 1, "view") if isinstance(item.node, ast.Call) else None):
                    self._included |= {p for p, _ in self._include(*self._put(view, item.path, item.given)) or () if p}
        for start in dict.fromkeys(roots or [p for p in places if p not in self._included]):
            self._walk(self._patterns(start), "", 0)
        self._left_out()

    def _left_out(self) -> None:
        """Notes the addresses that no list which was read leads to."""
        for path, file in self.project.files.items():
            if path in self.project.outside or "django" not in file.names.modules:
                continue
            for call in file.calls:
                if tail(call.func) in _PATHS and call not in self._walked and any(
                        v.kind == "ext" and v.name in _DJANGO_PATHS for v in self.project.eval(call.func, path)):
                    self.unclear.add((path, call.lineno))
        for site, calls in self._registered.items():
            if site not in self._answering and site[0] not in self.project.outside:
                self.unclear |= {(where, call.lineno) for call, where in calls if call.func.attr == "register"}

    def _patterns(self, path: str) -> list["_Item"]:
        """What the ``urlpatterns`` of a file list."""
        if path not in self._listed:
            self._listed[path] = []  # for circles
            bindings = self.project.files[path].names.module_bindings().get("urlpatterns", ())
            found = self._named(bindings, "urlpatterns", path, {}, 0)
            if found is None:
                found = self._starred("urlpatterns", path, 0)
            if found is None:
                for binding in bindings:
                    if isinstance(binding, ast.expr):
                        self._note(binding, path)
            self._listed[path] = found or []
        return self._listed[path]

    def _put(self, node: ast.expr | None, path: str, given: "_Given") -> tuple[ast.expr | None, str, "_Given"]:
        """What was given for a parameter, or the expression itself."""
        for _ in range(_MAX_DEPTH):
            handed = next((given[b] for b in self.project.files[path].names.bindings(node)
                           if isinstance(b, ast.arg) and isinstance(given.get(b), tuple)), None) \
                if given and isinstance(node, ast.Name) else None
            if handed is None:
                break
            node, path, given = handed
        return node, path, given

    def _handed(self, call: ast.Call, key: Key, path: str, given: "_Given") -> "_Given":
        """What a call gives the parameters of a function: an expression
        for each, and for ``**handlers`` one for each name."""
        file, function = self.project.files[key[0]], self.project.node(key)
        plain = [*function.args.posonlyargs, *function.args.args]
        found: _Given = dict(zip(reversed(plain), ((d, key[0], {}) for d in reversed(function.args.defaults))))
        found |= {a: (d, key[0], {}) for a, d in zip(function.args.kwonlyargs, function.args.kw_defaults) if d}
        if plain and plain[0] in file.selves:
            plain = plain[1:]
        at = next((i for i, a in enumerate(call.args) if isinstance(a, ast.Starred)), len(call.args))
        found |= {arg: (part, path, given) for arg, part in zip(plain, call.args[:at])}
        if function.args.vararg:
            found[function.args.vararg] = ast.Tuple(call.args[len(plain):], ast.Load()), path, given
        named = {k.arg: (k.value, path, given) for k in call.keywords if k.arg}
        for more in (k.value for k in call.keywords if not k.arg):
            named |= self._entries(more, path, given)
        for arg in (*plain, *function.args.kwonlyargs):
            if arg.arg in named:
                found[arg] = named.pop(arg.arg)
        if function.args.kwarg:
            found[function.args.kwarg] = named
        return found

    def _entries(self, node: ast.expr | None, path: str, given: "_Given",
                 depth: int = 0) -> dict[str, tuple[ast.expr, str, "_Given"]]:
        """A dict by its names, as far as they are written out."""
        node, path, given = self._put(node, path, given)
        if node is None or depth > _MAX_DEPTH:
            return {}
        if isinstance(node, ast.Name):
            for binding in self.project.files[path].names.bindings(node):
                if isinstance(binding, ast.arg) and isinstance(given.get(binding), dict):
                    return given[binding]
            node, path = self.project.alias(node, path)
        if isinstance(node, ast.Call) and tail(node.func) == "dict":
            found = {}
            for more in (*node.args[:1], *(k.value for k in node.keywords if not k.arg)):
                found |= self._entries(more, path, given, depth + 1)
            return found | {k.arg: (k.value, path, given) for k in node.keywords if k.arg}
        found = {}
        for name, value in zip(node.keys, node.values) if isinstance(node, ast.Dict) else ():
            if name is None:
                found |= self._entries(value, path, given, depth + 1)
            elif isinstance(name, ast.Constant) and isinstance(name.value, str):
                found[name.value] = value, path, given
        return found

    def _named(self, bindings: Iterable, name: str, path: str, given: "_Given",
               depth: int) -> list["_Item"] | None:
        """All that is put in the list of that name: where it is
        assigned, added to with ``+=``, or by ``extend`` and ``append``."""
        bindings = list(bindings)
        asked = path, name, tuple(b if isinstance(b, str) else id(b) for b in bindings), id(given) if given else 0
        if asked in self._naming:  # two files that import it from each other
            return []
        self._naming.add(asked)
        try:
            return self._all_named(bindings, name, path, given, depth)
        finally:
            self._naming.discard(asked)

    def _all_named(self, bindings: list, name: str, path: str, given: "_Given",
                   depth: int) -> list["_Item"] | None:
        file, found, told, unread = self.project.files[path], [], False, []
        for binding in bindings:
            if isinstance(binding, str):  # imported
                module, _, there = binding.rpartition(".")
                module = module + "." if not module.strip(".") else module
                items = None
                for value in self.project.lookup(module, path) if module.strip(".") or binding[:1] == "." else ():
                    if value.kind == "module" and value.path != path:
                        names = self.project.files[value.path].names.module_bindings()
                        items = self._named(names[there], there, value.path, {}, depth + 1) if there in names \
                            else self._starred(there, value.path, depth + 1)
                        if there == "urlpatterns":
                            self._included.add(value.path)
            elif isinstance(binding, ast.arg):
                items = self._items(*given[binding], depth + 1) if isinstance(given.get(binding), tuple) else None
            elif binding in file.added:
                items = self._items(file.added[binding], path, given, depth + 1)
                if items is None:
                    self._note(file.added[binding], path)
            elif isinstance(binding, ast.expr) and isinstance(getattr(binding, "ctx", ast.Load()), ast.Load):
                items = self._items(binding, path, given, depth + 1)
                if items is None:
                    unread.append(binding)
            else:
                items = None
            told |= items is not None
            found += items or ()
        for call, target in self._grown(path).get(name, ()):
            if any(b is one for b in file.names.bindings(target) for one in bindings) and call.args:
                items = self._items(call.args[-1], path, given, depth + 1)
                if items is None:
                    self._note(call.args[-1], path)
                found += items or ()
        if not told:  # who asked notes the whole
            return None
        for binding in unread:
            self._note(binding, path)
        return found

    def _starred(self, name: str, path: str, depth: int) -> list["_Item"] | None:
        """A list that comes in by ``from .urls import *``."""
        if depth > _MAX_DEPTH:
            return None
        for star in self.project.files[path].names.module_bindings().get("*", ()):
            items = self._named([star.removesuffix("*") + name], name, path, {}, depth + 1)
            if items is not None:
                return items
        return None

    def _grown(self, path: str) -> dict[str, list[tuple[ast.Call, ast.Name]]]:
        if path not in self._growing:
            found = self._growing[path] = defaultdict(list)
            for call in self.project.files[path].calls:
                if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name) \
                        and call.func.attr in ("append", "extend", "insert"):
                    found[call.func.value.id].append((call, call.func.value))
        return self._growing[path]

    def _items(self, node: ast.expr | None, path: str, given: "_Given", depth: int = 0) -> list["_Item"] | None:
        """The addresses a list holds, whatever file they are written in;
        None if it cannot be told."""
        node, path, given = self._put(node, path, given)
        if depth > _MAX_DEPTH or node is None or path not in self.project.files:
            return None
        asked = node, id(given) if given else 0
        if asked in self._listing:  # urlpatterns = urlpatterns + [...]
            return []
        self._listing.add(asked)
        try:
            return self._read_items(node, path, given, depth + 1)
        finally:
            self._listing.discard(asked)

    def _read_items(self, node: ast.expr, path: str, given: "_Given", depth: int) -> list["_Item"] | None:
        if isinstance(node, (ast.List, ast.Tuple, ast.ListComp, ast.GeneratorExp)):
            found = []
            for part in node.elts if isinstance(node, (ast.List, ast.Tuple)) else [node.elt]:
                items = self._items(part, path, given, depth)
                if items is None:
                    self._note(part, path)
                found += [item._replace(listed=True) for item in items or ()]
            return found
        if isinstance(node, ast.Starred):
            return self._items(node.value, path, given, depth)
        if isinstance(node, (ast.BinOp, ast.IfExp, ast.BoolOp)):
            parts = [node.left, node.right] if isinstance(node, ast.BinOp) else \
                [node.body, node.orelse] if isinstance(node, ast.IfExp) else node.values
            found = []
            for part in parts:
                items = self._items(part, path, given, depth)
                if items is None:
                    self._note(part, path)
                found += items or ()
            return found
        if isinstance(node, ast.Call):
            return self._called_items(node, path, given, depth)
        names = self.project.files[path].names
        if isinstance(node, ast.Name):
            if bindings := names.bindings(node) or names.module_bindings().get(node.id):
                return self._named(bindings, node.id, path, given, depth)
            return self._starred(node.id, path, depth)
        if isinstance(node, ast.Attribute):
            for value in self.project.eval(node.value, path):
                if value.kind == "module":
                    if node.attr == "urlpatterns":
                        self._included.add(value.path)
                    there = self.project.files[value.path].names.module_bindings()
                    return self._named(there.get(node.attr, ()), node.attr, value.path, {}, depth)
            if node.attr == "urls":
                return [_Item(node, path, given)]
        return None

    def _called_items(self, node: ast.Call, path: str, given: "_Given", depth: int) -> list["_Item"] | None:
        own = [v for v in self.project.eval(node.func, path)
               if self.project.is_function(v) and v.path not in self.project.outside]
        for value in own:
            # A function of the project that makes one address or a list.
            handed, found = self._handed(node, value.key, path, given), None
            function = self.project.node(value.key)
            first = [*function.args.posonlyargs, *function.args.args][:1]
            # Not what this call never gets to: if short: return shared
            without = skipped(node, function, bool(first) and first[0] in self.project.files[value.path].selves,
                              lambda one, other: None)
            for part in self.project.files[value.path].returned[function]:
                if part.lineno not in without and (items := self._items(part, value.path, handed, depth)) is not None:
                    found = (found or []) + items
            if found:
                # What makes one address stands for it where it is called.
                return [item if item.listed else item._replace(at=(path, node.lineno)) for item in found]
        if tail(node.func) in (*_PATHS, "i18n_patterns"):
            return [_Item(node, path, given)]
        # list(urls), format_suffix_patterns(urls)
        return self._items(node.args[0], path, given, depth) if node.args else None

    def _note(self, node: ast.expr, path: str) -> None:
        """Notes a part of a list that cannot be read, unless it is of
        another package: those are not of the project."""
        while isinstance(node, ast.Starred):
            node = node.value
        if isinstance(node, ast.Call) and tail(node.func) in ("import_string", "import_module"):
            self.unclear.add((path, node.lineno))  # of whatever it names
        project, base = self.project, node.func if isinstance(node, ast.Call) else node
        if isinstance(node, ast.Constant):
            return
        while base is not None:
            for value in project.eval(base, path):
                if value.kind == "ext" or value.path in project.outside or value.kind in ("def", "instance") \
                        and value.path in project.files and isinstance(project.node(value.key), ast.ClassDef) \
                        and project.bases(value.key)[1]:
                    return
            base = base.value if isinstance(base, ast.Attribute) else None
        self.unclear.add((path, node.lineno))

    def _include(self, node: ast.expr, path: str, given: "_Given",
                 ) -> list[tuple[str | None, tuple[ast.expr, str, "_Given"]]] | None:
        """What ``include(...)`` takes in: modules, or a list here. None
        if it is something else, [] if the module is not in the project."""
        if not (isinstance(node, ast.Call) and tail(node.func) == "include" and node.args):
            return None
        part = self._put(node.args[0], path, given)
        if isinstance(part[0], ast.Tuple) and part[0].elts:
            part = self._put(part[0].elts[0], *part[1:])
        if texts := self.project.texts(part[0], part[1]):
            if any(HOLE in text for text in texts):
                self.unclear.add((path, node.lineno))
            return [(v.path, part) for t in texts if HOLE not in t for v in self.project.lookup(t, path)
                    if v.kind == "module"]
        if modules := [v.path for v in self.project.eval(part[0], part[1]) if v.kind == "module"]:
            return [(module, part) for module in modules]
        return [(None, part)]

    def _written(self, node: ast.expr | None, path: str, given: "_Given") -> str:
        """A path, where a function puts it together from what it is given."""
        node, path, given = self._put(node, path, given)
        if given and isinstance(node, ast.JoinedStr):
            return "".join(part.value if isinstance(part, ast.Constant) else
                           self._written(part.value, path, given) or DYNAMIC for part in node.values)
        if given and isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return "".join(self._written(part, path, given) or DYNAMIC for part in (node.left, node.right))
        return self.text(node, path) or ""

    def _walk(self, items: Iterable["_Item"], prefix: str, depth: int,
              above: frozenset[ast.expr] = frozenset()) -> None:
        """``above``: the addresses these are included in."""
        if depth > _MAX_DEPTH:
            return
        for item in items:
            node, path, given = item.node, item.path, item.given
            if node in above:
                continue
            if isinstance(node, ast.Attribute):
                self._viewsets(node, path, prefix)
                continue
            if tail(node.func) == "i18n_patterns":
                # The language comes first, unless it is the usual one's turn.
                always = self.keyword(node, "prefix_default_language")
                bare = isinstance(always, ast.Constant) and always.value is False
                self._walk(self._items(ast.List(node.args, ast.Load()), path, given) or (),
                           prefix if bare else f"{prefix}{DYNAMIC}/", depth + 1, above)
                continue
            self._walked.add(node)
            if len(node.args) + len(node.keywords) < 2:
                continue
            where = self.argument(node, 0, "route")
            own = self._written(self.keyword(node, "regex") if where is None else where, path, given)
            if tail(node.func) != "path":
                own = _plain_path(own)
            view, there, handed = self._put(self.argument(node, 1, "view"), path, given)
            whole, at = prefix + own, item.at or (path, node.lineno)
            if view is None:
                continue
            if (inside := self._include(view, there, handed)) is not None:
                for module, part in inside:
                    if module:
                        self._walk(self._patterns(module), whole, depth + 1, above | {node})
                    elif (found := self._items(*part)) is None:
                        self._note(part[0], part[1])
                    elif DYNAMIC not in own or all(one.node is not node for one in found):
                        self._walk(found, whole, depth + 1, above | {node})
                    # else urlpatterns = [path(settings.PREFIX, include(urlpatterns))]:
                    # all of them once more, where an installation wants that
                if not inside and (at[0], view.lineno) not in self.unclear:
                    self._django(ANY, whole, None, *at)  # of another package
                continue
            if isinstance(view, ast.Attribute) and view.attr == "urls":
                continue  # admin.site.urls: made by the framework
            # {"GET": get_user, "PATCH": update_user}: one function that
            # hands on to another for each method.
            by_verb = {verb: value for verb, value in self._entries(
                self.argument(node, 2, "kwargs"), path, given).items() if verb.lower() in VERBS and verb.isupper()}
            if by_verb:
                before = [*self._own_functions(view, there), *self._wrapping(view, there, handed)]
                for verb, value in by_verb.items():
                    part = self._put(*value)
                    if isinstance(part[0], ast.Tuple) and part[0].elts:  # (view, {"a_flag"})
                        part = self._put(part[0].elts[0], *part[1:])
                    self._serve(part, whole, at, verb, before)
                continue
            self._serve((view, there, handed), whole, at)

    def _serve(self, given_view: tuple[ast.expr, str, "_Given"], whole: str, at: Site,
               verb: str | None = None, before: Iterable[Key] = ()) -> None:
        """The endpoints a view answers at a path, all or for one method."""
        view, path, given = given_view
        if made := self._view_class(view, path, given):
            call, where, _ = self._as_view(view, path, given)
            for method, key in self._class_methods(made, None, self._actions(call), (call, where)):
                first, hooks = self._checked(made, call, where)
                self._django(verb or method, whole, key, *at,
                             [*before, *self._wrapping(view, path, given), *first], hooks, made)
            return
        first = [*before, *self._wrapping(view, path, given)]
        for value in self.project.eval(view, path):  # LatestPosts(), a feed
            if value.kind == "instance" and value.path in self.project.files \
                    and (answers := self.project.method(value.key, "__call__")):
                self._django(verb or ANY, whole, self._bound(value.key, answers), *at, first, (), value.key)
                return
        keys = self._own_functions(view, path)
        while isinstance(view, ast.Call) and not keys and view.args:
            view, path, given = self._put(view.args[0], path, given)
            keys = self._own_functions(view, path)
        if len(keys) == 1:
            checks, hooks = self._checked_function(keys[0])
            for method in [verb] if verb else self._allowed(keys[0]):
                self._django(method, whole, keys[0], *at, [*first, *checks], hooks)
        else:
            self._django(verb or ANY, whole, None, *at)

    def _django(self, method: str, url: str, key: Key | None, path: str, line: int,
                first: Iterable[Key] = (),
                hooks: Iterable[tuple[str, tuple[Key, int, str]]] = (), home: Key | None = None) -> None:
        self.routes.append(Route(method, "/" + url.lstrip("/"), "Django", key, path, line,
                                 first=list(first), hooks=list(hooks), home=home, through=[*self._middleware]))

    @cached_property
    def _middleware(self) -> list[tuple[Key, int, str]]:
        """The functions of the project's own middleware."""
        project, found = self.project, []
        for name, (path, line) in project.settings.middleware.items() if project.settings else ():
            for value in project.lookup(name, path):
                if project.is_class(value) and value.path not in project.outside:
                    keys = [self._bound(value.key, key) for method in (
                        "process_request", "process_view", "__call__", "process_template_response", "process_response")
                        if (key := project.method(value.key, method))]
                elif project.is_function(value):  # gives the function that answers
                    keys = [value.key, *(v.key for v in project.returns(value.key) if project.is_function(v))]
                else:
                    continue
                found += [(key, line, path) for key in keys]
        return found

    def _own_functions(self, node: ast.expr, path: str) -> list[Key]:
        return [key for key in self.functions(node, path) if key[0] not in self.project.outside]

    def _wrapping(self, node: ast.expr | None, path: str, given: "_Given") -> list[Key]:
        """What Django runs for ``login_required(view)`` in a list of
        addresses, or for ``@method_decorator(login_required, "dispatch")``."""
        found = []
        while isinstance(node, ast.Call):
            found += [key for key in (*self.functions(node, path), *self.functions(node.func, path))
                      if key[0] in self.project.outside
                      and isinstance(self.project.node(key), (ast.FunctionDef, ast.AsyncFunctionDef))]
            found += self.project.asked(node.func, path)
            node, path, given = self._put(node.args[0] if node.args else None, path, given)
        return found

    def _checked_function(self, key: Key) -> tuple[list[Key], list[tuple[str, tuple[Key, int, str]]]]:
        """The same as ``_checked`` for a function with ``@api_view``."""
        given = {}
        for decorator in self.project.node(key).decorator_list:
            if isinstance(decorator, ast.Call):
                given[tail(decorator.func)] = decorator
        views = [v.key for v in self.project.lookup("rest_framework.views.APIView", key[0]) if self.project.is_class(v)]
        if "api_view" not in given or not views:
            return [], []
        return self._checked(views[0], None, key[0], {
            name: call.args[0] for name, call in given.items() if name.endswith("_classes") and call.args}, key)

    def _allowed(self, key: Key) -> list[str]:
        """The methods the decorators of a view let through."""
        node = self.project.node(key)
        for decorator in node.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            name = tail(call.func if call else decorator)
            if name in ("require_http_methods", "api_view"):
                if call and call.args:
                    return self.methods(call.args[0]) or [ANY]
                return ["GET"]
            if name in ("require_POST", "require_GET"):
                return [name.removeprefix("require_")]
            if name == "require_safe":
                return ["GET", "HEAD"]
        return [ANY]

    # Django REST framework

    @cached_property
    def _registered(self) -> dict[Site, list[tuple[ast.Call, str]]]:
        """What is registered on each router, wherever that is done."""
        found = defaultdict(list)
        for path, file in self.project.files.items():
            for call in file.calls:
                if not isinstance(call.func, ast.Attribute):
                    continue
                on = call.func.value
                if call.func.attr == "extend" and isinstance(on, ast.Attribute) and on.attr == "registry":
                    on = on.value  # router.registry.extend(other.registry)
                elif call.func.attr != "register" or len(call.args) + len(call.keywords) < 2:
                    continue
                if site := self._router(on, path):
                    found[site].append((call, path))
        return found

    def _router(self, node: ast.expr, path: str) -> Site | None:
        made, where = self.project.alias(node, path)
        if isinstance(made, ast.Call) and (tail(made.func).endswith("Router") or any(
                base.startswith("rest_framework.routers.") for v in self.project.eval(made.func, where)
                if self.project.is_class(v) for base in self.project.bases(v.key)[1])):
            return where, self.project.files[where].call_index[made]
        return None

    def _viewsets(self, node: ast.Attribute, path: str, prefix: str) -> None:
        """``router.urls``"""
        if (site := self._router(node.value, path)) is None:
            self._note(node.value, path)
        else:
            self._registry(site, prefix, self.project.files[site[0]].calls[site[1]], {site})

    def _nested(self, router: ast.Call, path: str, depth: int = 0) -> list[str]:
        """What stands before the addresses of a router of
        drf-nested-routers, one part for each router above it."""
        if not tail(router.func).startswith("Nested") or depth > _MAX_DEPTH:
            return []
        parts = []
        above = self.argument(router, 0, "parent_router")
        if above := above and self._router(above, path):
            parts = self._nested(self.project.files[above[0]].calls[above[1]], above[0], depth + 1)
        prefix = self.text(self.argument(router, 1, "parent_prefix"), path) or ""
        lookup = self.text(self.keyword(router, "lookup"), path) or f"nested_{len(parts) + 1}"
        return [*parts, f"{_plain_path(prefix).strip('/')}/<{lookup}_pk>/"]

    def _registry(self, site: Site, prefix: str, router: ast.Call, seen: set[Site]) -> None:
        self._answering.add(site)
        end = self.keyword(router, "trailing_slash")
        end = "" if isinstance(end, ast.Constant) and end.value is False else "/"
        prefix += "".join(self._nested(router, site[0]))
        for call, where in self._registered.get(site, ()):
            if call.func.attr == "extend":
                other = call.args[0] if call.args else None
                if isinstance(other, ast.Attribute) and (inner := self._router(other.value, where)) \
                        and inner not in seen:
                    self._registry(inner, prefix, router, seen | {inner})
                continue
            own = _plain_path(self.text(self.argument(call, 0, "prefix"), where) or "").strip("/")
            base = prefix + own + ("/" if own else "")
            classes = [v.key for v in self.project.eval(self.argument(call, 1, "viewset"), where)
                       if self.project.is_class(v)]
            for key in classes:
                self._viewset(key, base, end, where, call)
            if not classes:
                self._django(ANY, base[:-1] + end if own else base, None, where, call.lineno)

    def _viewset(self, key: Key, base: str, end: str, path: str, call: ast.Call) -> None:
        owners, outside = self.project.bases(key)
        taken = {name: value for owner in reversed(owners)
                 for name, value in self.project.class_of(owner).attributes.items()}
        given = [value for value, _ in taken.get("http_method_names", ()) if value is not None]
        verbs = self.methods(given[0]) if len(given) == 1 else None
        lookup = [value for value, _ in (taken.get("lookup_url_kwarg") or taken.get("lookup_field") or ())]
        one = f"<{(self.text(lookup[0], owners[0][0]) if lookup else None) or 'pk'}>"
        whole = base.removesuffix("/")
        shown = False

        def add(verb: str, url: str, method: Key, settings: ast.Call | None = None) -> None:
            nonlocal shown
            shown = True
            if verbs is None or verb in verbs or DYNAMIC in verbs:
                self._django(verb, url, self._bound(key, method, settings, method[0]), path, call.lineno,
                             *self._checked(key, settings, method[0]), key)

        for action, (verb, single) in _VIEWSET.items():
            if method := self.project.method(key, action):
                add(verb.upper(), f"{base}{one}{end}" if single else whole + end if whole else base, method)
        for owner in owners:
            for name, index in self.project.class_of(owner).methods.items():
                method = owner[0], index
                if self.project.method(key, name) != method:
                    continue  # another class put its own there
                for decorator in getattr(self.project.node(method), "decorator_list", ()):
                    for url, verb, settings in self._action(decorator, method, one):
                        add(verb, base + url + end, method, settings)
        if not shown or any(name.endswith("ViewSet") for name in outside):
            self._django(ANY, whole + end if whole else base, key, path, call.lineno)

    def _action(self, node: ast.expr, method: Key, one: str) -> Iterator[tuple[str, str, ast.Call | None]]:
        """``@action(detail=True)``, and ``@publish.mapping.delete``
        for another method of the same address."""
        made, settings, verbs = method, node, None
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) \
                and node.value.attr == "mapping" and isinstance(node.value.value, ast.Name):
            qualname, verbs = self.project.qualname(method), [node.attr.upper()]
            at = self.project.files[method[0]].top.get(
                f"{qualname.rpartition('.')[0]}.{node.value.value.id}")
            if at is None:
                return
            made = method[0], at
            settings = next((d for d in self.project.node(made).decorator_list
                             if isinstance(d, ast.Call) and tail(d.func) == "action"), None)
        if not isinstance(settings, ast.Call) or tail(settings.func) != "action":
            return
        detail = self.argument(settings, 1, "detail")
        single = isinstance(detail, ast.Constant) and detail.value is True
        url = _plain_path(self.text(self.keyword(settings, "url_path"), made[0]) or "") \
            or self.project.node(made).name
        for verb in verbs or self.methods(self.argument(settings, 0, "methods")) or ["GET"]:
            yield f"{one}/{url}" if single else url, verb, settings

    def _bound(self, key: Key, method: Key, settings: ast.Call | None = None, where: str = "") -> Key:
        """A method as it runs for a class that may only inherit it, with
        what ``as_view()`` or ``@action`` puts in place of names of the class."""
        made = ()
        if settings and self._of_framework(key) and any(k.arg not in _ABOUT_ACTIONS for k in settings.keywords):
            made = where, self.project.files[where].call_index[settings], ()
        return self.project.bind(Value("instance", *key[:2], made=made), method)

    def _of_framework(self, key: Key) -> bool:
        """Whether a class is a view of Django or its REST framework."""
        outside = self.project.outside
        return bool(outside) and any(owner[0] in outside for owner in self.project.bases(key)[0])

    def _checked(self, key: Key, settings: ast.Call | None = None, where: str = "",
                 named: dict[str, ast.expr] | None = None, home: Key | None = None,
                 ) -> tuple[list[Key], list[tuple[str, tuple[Key, int, str]]]]:
        """What the framework runs before the method; then what decides
        who a request is from and what it may do, and the filters of the
        view, each with the method of the framework that asks it."""
        project, hooks = self.project, []
        if not self._of_framework(key) or not (first := project.method(key, "dispatch")):
            return [], hooks
        owners = project.bases(key)[0]
        before = []
        for owner in owners if home is None else ():
            for decorator in project.node(owner).decorator_list:
                if isinstance(decorator, ast.Call) and tail(decorator.func) == "method_decorator" and decorator.args:
                    part = decorator.args[0]
                    for one in part.elts if isinstance(part, (ast.List, ast.Tuple)) else [part]:
                        before += [v for f in self.functions(one, owner[0]) if f[0] in project.outside
                                   for v in [f, *(r.key for r in project.returns(f) if project.is_function(r))]]
        for name, asked in (("authentication_classes", {"authenticate": "perform_authentication"}),
                            ("permission_classes", {"has_permission": "check_permissions",
                                                    "has_object_permission": "check_object_permissions"}),
                            ("throttle_classes", {"allow_request": "check_throttles"}),
                            ("filter_backends", {"filter_queryset": "filter_queryset"})):
            place, given = "", self.keyword(settings, name) if settings else (named or {}).get(name)
            if given is not None:
                place = where
            for owner in owners if given is None else ():
                if values := project.class_of(owner).attributes.get(name):
                    place, given = owner[0], values[0][0]
                    break
            if given is None:
                continue
            given, place = project.alias(given, place)
            for part in ast.walk(given):  # [IsOwner | IsAdmin]
                if not isinstance(part, (ast.Name, ast.Attribute)):
                    continue
                for value in project.eval(part, place):
                    if not project.is_class(value):
                        continue
                    for method, trigger in asked.items():
                        if at := project.method(value.key, method):
                            # What the settings name is shown at the class.
                            shown = home or key
                            item = self._bound(value.key, at), *((part.lineno, place) if place not in project.outside
                                                                 else (project.node(shown).lineno, shown[0]))
                            hooks.append((trigger, item))
        return [*before, self._bound(key, first, settings, where)], list(dict.fromkeys(hooks))


def _plain_path(pattern: str) -> str:
    """A regular expression of ``re_path`` written as ``path`` would:
    ``^users/(?P<id>[0-9]+)/$`` is ``users/<id>/``."""
    out, at = "", 0
    pattern = pattern.removeprefix("^").removesuffix("$")
    while at < len(pattern):
        if pattern[at] == "\\" and at + 1 < len(pattern):
            out += pattern[at + 1] if not pattern[at + 1].isalnum() else pattern[at:at + 2]
            at += 2
        elif pattern[at] == "(":
            start, depth, in_set = at, 0, False
            while at < len(pattern):
                if pattern[at] == "\\":
                    at += 1
                elif in_set or pattern[at] == "[":
                    in_set = pattern[at] != "]"
                elif pattern[at] in "()":
                    depth += 1 if pattern[at] == "(" else -1
                at += 1
                if not depth:
                    break
            group = pattern[start:at]
            named = re.match(r"\(\?P<(\w+)>", group)
            # May the value hold a slash?
            kind = "path:" if re.search(r"(?<!\\)\.[*+]", group) else ""
            out += f"<{kind}{named[1] if named else 'arg'}>"
        else:
            out += pattern[at]
            at += 1
    return out


def find_routes(project: Project, is_test: Callable[[str], bool],
                ) -> tuple[list[Route], list[tuple[str, int]]]:
    """All endpoints, by path, then where others are declared in a way
    that cannot be followed. Those in tests are left out."""
    finder = _Finder(project)
    for path, file in project.files.items():
        if not is_test(path) and path not in project.outside:
            finder.web(file)
    finder.django()
    unique = {(r.method, r.url, r.handler, r.path, r.line): r for r in finder.finish()}
    return sorted((r for r in unique.values() if not is_test(r.path)),
                  key=lambda r: (r.url, r.method, r.path, r.line)), sorted(
                      place for place in finder.unclear if not is_test(place[0]))
