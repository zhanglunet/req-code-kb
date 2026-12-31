"""From an endpoint, a task or a command to the functions it runs, their SQL and the tables.

Every step carries a file and line of the commit. What the source does
not settle is said, not guessed: a call that may lead to several
functions, one that leads nowhere known, SQL put together at run time.
Nothing is run and no database is asked (docs/chain.md).
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import NamedTuple

from . import ontology
from .atoms import Snapshot, SnapshotError
from .branches import skipped
from .entries import ASYNC, HTTP, KINDS, PAGE, PREPARED, PREPARING, SCHEDULE, SENDING, Found, \
    find_entries, task_of
from .interfaces import DYNAMIC
from .missed import incomplete, unsupported, without_any
from .requests import ENDPOINT, connect
from .routes import ANY, Route, find_routes
from .sqltables import HOLE, READ, SCHEMA, WRITE, looks_like_sql, tables_in
from .templates import BLOCKS, app_of, is_template
from .values import FRAMEWORK_MODELS, FUNCTIONS, USER_RELATIONS, Key, Project, Relation, Value, tail
from .treesitter import SCRIPTS
from .words import is_test_path

_TEMPLATE = os.path.join(os.path.dirname(__file__), "chain.html")
MENTION = "mention"  # a model used without saying how, as in a condition
OPERATIONS = {WRITE: "写", READ: "读", SCHEMA: "改结构", MENTION: "提到"}
# How one function leads to another.
CALL, DEPENDS, DECORATOR, REFERENCE, OVERRIDE = "call", "depends", "decorator", "reference", "override"
GROUP = "group"  # of commands
CANDIDATES = "candidates"  # one of several functions, all of them given
BEFORE, MIDDLEWARE = "before", "middleware"  # of a request
EVENT, RENDER, REQUEST = "event", "render", "request"  # in a front end
FRAMEWORK = "framework"  # by way of code of a framework
WAYS = {CALL: "", DEPENDS: "依赖注入", DECORATOR: "装饰器", REFERENCE: "只是引用，不一定执行",
        OVERRIDE: "可能是这个子类的实现", ASYNC: "放到后台异步执行",
        PREPARED: "准备好了后台任务，不一定投递", GROUP: "命令组，先执行",
        CANDIDATES: "可能是这几个里的一个", BEFORE: "先执行", MIDDLEWARE: "中间件，先执行",
        EVENT: "操作时执行", RENDER: "页面里的组件", REQUEST: "发请求", FRAMEWORK: "由框架调用"}
UNLIKELY = "按传入的参数走不到这里，不一定执行"
SURE = {CALL, DEPENDS, DECORATOR, ASYNC, GROUP, BEFORE, MIDDLEWARE, EVENT, RENDER, REQUEST,
        FRAMEWORK}
_SQL_CALLS = {"execute", "executemany", "executescript", "execute_sql", "raw", "text", "fetch",
              "fetchrow", "fetchval", "fetch_all", "fetch_one", "fetch_val", "read_sql",
              "read_sql_query", "exec_driver_sql", "mogrify", "iterate", "query", "sql", "SQL"}
_ORM = {"sqlalchemy", "sqlmodel", "flask_sqlalchemy"}
_STATEMENTS = {"select": READ, "exists": READ, "insert": WRITE, "update": WRITE, "delete": WRITE}
_WRITING = {"create", "acreate", "bulk_create", "abulk_create", "get_or_create", "aget_or_create",
            "update_or_create", "aupdate_or_create", "bulk_update", "abulk_update", "update",
            "aupdate", "delete", "adelete", "insert", "create_user", "create_superuser"}
_JOINING = {"add", "aadd", "remove", "aremove", "set", "aset", "clear", "aclear"}
# Methods of a user that read what the user may do, unless it may do all.
_PERMITTING = {"has_perm", "has_perms", "has_module_perms", "get_all_permissions", "get_group_permissions",
               "get_user_permissions"}
_SIGNALS = {"pre_save", "post_save", "pre_delete", "post_delete"}
_SAVING = {"save", "asave", "delete", "adelete"}
# How SQLAlchemy loads the other side of a relation: in the same query, or in
# one of its own that is only sent when there are rows to load it for.
_EAGER = {"joined": READ, False: READ, "selectin": MENTION, "subquery": MENTION, "immediate": MENTION}
# What makes a query give something other than whole rows.
_NO_ROWS = {"count", "with_entities", "with_only_columns", "exists", "delete", "update", "load_only"}
_LOADING = {"joinedload": READ, "selectinload": MENTION, "subqueryload": MENTION}
# Those that a query gives in place of what the model says.
_OVERRIDING = {"lazyload", "noload", "raiseload", "selectinload", "subqueryload", "immediateload"}
_SESSION_WRITES = {"add", "add_all", "delete", "merge", "bulk_save_objects",
                   "bulk_insert_mappings", "bulk_update_mappings"}
_SESSION_READS = {"get", "query", "get_one", "refresh", "get_or_404", "first_or_404"}
_SESSION_RE = re.compile(r"(?:^|[._])(?:session|sess|db|conn|connection|s)(?:\(\))?$", re.I)
# Names Python's own types have methods of as well. A call of one of these
# on something unknown is kept, but counted rather than listed.
_COMMON = {name for kind in (dict, list, set, str, bytes, re.Match, io.TextIOWrapper)
           for name in dir(kind)}
_SHOWN_SQL = 1500
KNOWN = ("目前认 Python、Java（Spring）、TypeScript 和 JavaScript 常见框架的接口，自己判断路径的写法，React、Vue 和 Next.js 的页面，"
         "以及常见库的定时任务、后台任务、消息消费和命令（docs/chain.md）。")


@dataclass(frozen=True)
class Table:
    name: str
    path: str = ""
    line: int = 0
    model: str = ""  # the class standing for it
    derived: bool = False  # named by the framework's rule, not in the code
    # Its class and those above it: path, name, and the lines outside functions.
    body: tuple[tuple[str, str, int, int], ...] = ()


@dataclass
class Access:
    line: int
    how: str
    table: str
    by: str  # "sql" or "orm"
    lines: set[int] = field(default_factory=set)  # all of them


@dataclass
class Step:
    """A function, or the body of a class, and what it does itself."""

    calls: dict[Key, tuple[int, str]] = field(default_factory=dict)  # -> line, way
    # The places of certain calls, with the lines of the other function
    # that the arguments there keep from running.
    sites: dict[Key, dict[int, frozenset[int]]] = field(default_factory=dict)
    accesses: list[Access] = field(default_factory=list)
    sql: list[tuple[int, str]] = field(default_factory=list)
    # Line, what it is, and whether it may well be a method of dict and the like.
    unknown: list[tuple[int, str, bool]] = field(default_factory=list)


# --- tables ---------------------------------------------------------------

def _snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def _find_models(project: Project) -> dict[Key, Table]:
    """Classes standing for a table, with its name."""
    found = {}
    for path, file in project.files.items():
        for index, (qualname, node, _) in enumerate(file.definitions):
            if isinstance(node, ast.ClassDef) and (named := _table_of(project, (path, index))):
                found[path, index] = Table(named[0], path, node.lineno, qualname, named[1],
                                           _body(project, (path, index)))
    for name, table in FRAMEWORK_MODELS.items():
        found[name, -1] = Table(table, model=name.rpartition(".")[2], derived=True)
    return found


def _body(project: Project, key: Key) -> tuple[tuple[str, str, int, int], ...]:
    found = []
    for owner in project.bases(key)[0]:
        node = project.node(owner)
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        for part in [p for p in node.body if isinstance(p, FUNCTIONS)]:
            head = min([part.lineno, *(d.lineno for d in part.decorator_list)])
            if head > start:
                found.append((owner[0], project.qualname(owner), start, head - 1))
            start = part.end_lineno + 1
        if start <= node.end_lineno:
            found.append((owner[0], project.qualname(owner), start, node.end_lineno))
    return tuple(found)


def _table_of(project: Project, key: Key) -> tuple[str, bool] | None:
    path, node = key[0], project.node(key)
    own = project.class_of(key)
    if given := own.attributes.get("__tablename__"):
        texts = project.texts(given[0][0], path)
        return (texts[0].replace(HOLE, DYNAMIC) if texts and len(texts) == 1 else DYNAMIC), False
    if any(k.arg == "table" and isinstance(k.value, ast.Constant) and k.value.value is True
           for k in node.keywords):
        return node.name.lower(), True  # SQLModel
    owners, outside = project.bases(key)
    if any(base == "django.db.models.Model" or base in FRAMEWORK_MODELS
           or base.startswith(("django.contrib.auth.models.Abstract", "django.contrib.gis.db.models"))
           for base in outside):
        meta = own.methods.get("Meta")
        settings = project.class_of((path, meta)).attributes if meta is not None else {}
        if (abstract := settings.get("abstract")) and getattr(abstract[0][0], "value", None) is True:
            return None
        if given := settings.get("db_table"):
            texts = project.texts(given[0][0], path)
            return (texts[0].replace(HOLE, DYNAMIC) if texts else DYNAMIC), False
        return f"{app_of(path)}_{node.name.lower()}", True
    if any(base.startswith("flask_sqlalchemy.") and base.endswith(".Model") for base in outside):
        if any(k.arg == "abstract" for k in node.keywords) or "__abstract__" in own.attributes:
            return None
        # A table is only made for a class with a primary key of its own.
        if owner := next((o for o in owners[1:] if _table_of(project, o)), None):
            if not any("primary_key" in ast.unparse(value) for pairs in own.attributes.values()
                       for value, _ in pairs if value is not None):
                return _table_of(project, owner)
        return _snake(node.name), True
    if any(name in ("__tablename__", "__table__") for o in owners for name in
           (*project.class_of(o).attributes, *project.class_of(o).methods)) \
            and any("Column" in ast.unparse(v) or "Mapped" in ast.unparse(a or v)
                    for pairs in own.attributes.values() for v, a in pairs if v is not None):
        return DYNAMIC, False  # named by a rule in a class above it
    return None


# --- what one function does -------------------------------------------------

class _Reader:
    def __init__(self, project: Project, entries: Found | None = None) -> None:
        self.project, self.entries = project, entries or Found()
        self.models = _find_models(project)
        self.classes: dict[str, list[Key]] = defaultdict(list)
        for path, file in project.files.items():
            for index, (_, node, _) in enumerate(file.definitions):
                if isinstance(node, ast.ClassDef):
                    self.classes[node.name].append((path, index))
        self.uses = 0  # of tables, however often the same
        self.users = {value.key for value in project.user}

    def model(self, value: Value) -> Key | None:
        """The model a value is, holds, or is a query of."""
        if value.kind == "ext":
            return (value.name, -1) if value.name in FRAMEWORK_MODELS else None
        if value.kind == "def" and not self.project.is_class(value):
            return None
        if value.kind not in ("def", "instance", "rows"):
            return None
        if value.path not in self.project.files:
            return value.key if value.key in self.models else None
        return next((k for k in self.project.bases(value.key)[0] if k in self.models), None)

    def made_table(self, value: Value) -> str | None:
        """The name of ``Table("name", ...)`` of SQLAlchemy."""
        if value.kind != "ext" or not value.path or value.last != "Table" \
                or value.package not in _ORM or not value.name.endswith("Table()"):
            return None
        call = self.project.files[value.path].calls[value.index]
        texts = self.project.texts(call.args[0], value.path) if call.args else None
        return texts[0].replace(HOLE, DYNAMIC) if texts and len(texts) == 1 else DYNAMIC

    def tables(self, node: ast.expr, path: str, kinds: tuple = ("def", "instance", "rows"),
               ) -> set[str]:
        """Tables an expression is about: a model, one of its columns,
        or a query of it."""
        found = set()
        while True:
            for value in self.project.eval(node, path):
                if (key := self.model(value)) and (value.kind in kinds or value.kind == "ext"):
                    found.add(self.models[key].name)
                elif table := self.made_table(value):
                    found.add(table)
            if found or not isinstance(node, ast.Attribute):
                return found
            node = node.value

    def read(self, key: Key) -> Step:
        """What a definition does itself: functions inside it speak for
        themselves, and so do the methods of a class."""
        with self.project.running_for(key[2] if len(key) > 2 else ()):
            return self._read(key)

    def _read(self, key: Key) -> Step:
        project, path, node = self.project, key[0], self.project.node(key)
        file, step = self.project.files[path], Step()
        self.seen: dict[tuple[str, str], Access] = {}
        if isinstance(node, ast.ClassDef):
            start = [part for part in node.body if not isinstance(part, (*FUNCTIONS, ast.ClassDef))]
        else:
            start = [*node.args.defaults, *filter(None, node.args.kw_defaults), *node.body]
            for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
                self._injected(arg, file, step)
        for decorator in node.decorator_list:
            self._decorator(decorator, path, step)
        work = deque(start)
        called = set()
        # (a.s() | b.s()).delay(), or the same by way of a variable
        self.submits = any(
            isinstance(part, ast.Attribute) and part.attr in ("delay", "apply_async") and not any(
                task_of(project, self.entries.tasks, v) for v in project.eval(part.value, path))
            for one in start for part in ast.walk(one)) if self.entries.tasks else False
        self.making = getattr(node, "name", "") == "__init__"  # nothing is written yet
        self.written: set[ast.Call] = set()  # queries that are part of a write
        self.rowless: set[ast.Call] = set()  # those that give no whole rows
        self.chosen: dict[ast.Call, set[str]] = {}  # by the call that asks for the rows
        while work:
            part = work.popleft()
            if isinstance(part, (*FUNCTIONS, ast.ClassDef)):
                work.extend(part.decorator_list)
                continue
            if isinstance(part, ast.Call):
                called.add(part.func)
                self._call(part, path, step)
            elif isinstance(part, (ast.Name, ast.Attribute)) and isinstance(part.ctx, ast.Load):
                self._name(part, path, step, part in called)
            elif isinstance(part, ast.Attribute) and isinstance(part.ctx, ast.Store):
                self._stored(part, path, step, node)
            annotation = getattr(part, "annotation", None)
            work.extend(c for c in ast.iter_child_nodes(part) if c is not annotation)
        step.accesses.sort(key=lambda a: a.line)
        # A condition naming a model adds nothing to a query of it.
        known = {a.table for a in step.accesses if a.how != MENTION}
        step.accesses = [a for a in step.accesses if a.how != MENTION or a.table not in known]
        step.calls.pop(key, None)
        return step

    def _lead(self, step: Step, key: Key, line: int, way: str,
              skips: frozenset[int] = frozenset()) -> None:
        if way in SURE:
            sites = step.sites.setdefault(key, {})
            sites[line] = sites.get(line, skips) & skips
        old = step.calls.get(key)
        if old is None or old[1] not in SURE and way in SURE:
            step.calls[key] = line, way

    @cached_property
    def _parents(self) -> dict[str, list[str]]:
        """The tables that hold a part of each row of another: those of
        the models that a model with a table of its own inherits from."""
        found = defaultdict(set)
        for key, table in self.models.items():
            for above in self.project.bases(key)[0] if key[0] in self.project.files else ():
                if above in self.models:
                    found[table.name] |= {self.models[above].name} - {table.name, DYNAMIC}
                if self._is_concrete(above):  # whole rows in its own table
                    break
        return {name: sorted(above) for name, above in found.items() if above and name != DYNAMIC}

    def _is_concrete(self, key: Key) -> bool:
        """``__mapper_args__ = {"concrete": True}``"""
        return any(isinstance(name, ast.Constant) and name.value == "concrete"
                   and isinstance(value, ast.Constant) and value.value is True
                   for given, _ in self.project.class_of(key).attributes.get("__mapper_args__", ())
                   if isinstance(given, ast.Dict) for name, value in zip(given.keys, given.values))

    def _chosen(self, node: ast.Call) -> set[str]:
        """The relations a query says itself how to load:
        ``.options(lazyload(Post.tag))``; "*" for all of them."""
        found = set(self.chosen.get(node, ()))
        for call in _chain(node):
            for part in [*(call.args if tail(call.func) == "options" else ()),
                         *(k.value for k in call.keywords if k.arg == "options")]:
                for one in part.elts if isinstance(part, (ast.List, ast.Tuple)) else [part]:
                    for loader in _chain(one):
                        # Only the first is about the model that is asked for.
                        if tail(loader.func) in _OVERRIDING and loader.args and not any(_chain(loader.func)):
                            what = loader.args[0]
                            found.add(what.value if isinstance(what, ast.Constant) else tail(what))
        return found

    def _with_rows(self, step: Step, line: int, how: str, model: Key, seen: tuple = (),
                   chosen: set[str] = frozenset()) -> None:
        """What SQLAlchemy loads together with rows of a model:
        ``relationship(lazy="joined")``."""
        project = self.project
        if model[0] not in project.files or self._is_django(model):
            return
        for owner in project.bases(model)[0]:
            for name, pairs in project.class_of(owner).attributes.items():
                for given, _ in pairs:
                    if not isinstance(given, ast.Call) or tail(given.func) not in ("relationship", "Relationship"):
                        continue
                    lazy = next((k.value.value for k in given.keywords if k.arg == "lazy"
                                 and isinstance(k.value, ast.Constant)), None)
                    if chosen & {name, "*"}:
                        continue
                    if lazy is None or (now := _EAGER.get(lazy)) is None or (owner, name) in seen:
                        continue
                    now = how if now == READ else MENTION
                    for table in self._secondary(given, owner[0], owner):
                        self._use(step, line, now, table)
                    for value in project.attribute(Value("instance", *model), name):
                        if other := self.model(value):
                            self._use(step, line, now, self.models[other].name)
                            self._with_rows(step, line, now, other, (*seen, (owner, name)))

    def _use(self, step: Step, line: int, how: str, table: str, by: str = "orm",
             alone: bool = False) -> None:
        self.uses += 1
        for more in self._parents.get(table, ()) if by == "orm" and not alone else ():
            self._use(step, line, how, more, "")
        if (table, how) not in self.seen:
            self.seen[table, how] = access = Access(line, how, table, by)
            step.accesses.append(access)
        self.seen[table, how].lines.add(line)

    def fields(self, key: Key, step: Step) -> None:
        """What a serializer of Django REST framework, or a form of
        Django, does for its fields."""
        project, name = self.project, self.project.qualname(key).rpartition(".")[2]
        if name in ("_clean_fields", "_options") and len(key) > 2:
            self._cleaned(key, name, step)
        if len(key) < 3:
            return
        self._related(key, name, step)
        if name not in ("to_representation", "to_internal_value"):
            return
        owners = [owner for owner in project.bases(key[2][:2])[0] if owner[0] not in project.outside]
        value = Value("instance", *key[2][:2], made=key[2][2])

        def lead(method: str, way: str = CALL) -> None:
            for found in project.attribute(value, method):
                if project.is_function(found) and found.path not in project.outside:
                    self._lead(step, found.runs, 0, way)

        def nested(call: ast.Call, path: str) -> None:
            """Another serializer as a field: there may be no rows for it."""
            for other in project.eval(call, path):
                if other.kind == "instance" and other.path in project.files:
                    for method in project.attribute(other, inner):
                        if project.is_function(method):
                            self._lead(step, method.runs, 0, REFERENCE)

        fields, meta = self._declared(owners), self._meta(owners)
        inner = "run_validation" if name == "to_internal_value" else name
        if name == "to_internal_value":
            for method in dict.fromkeys(m for owner in owners for m in project.class_of(owner).methods):
                if method.startswith("validate_") \
                        and (way := self._validated(fields, meta, method.removeprefix("validate_"))):
                    lead(method, way)
            for field_, (call, path) in fields.items():
                if isinstance(call, ast.Call) and not _says(call, "read_only") and not self._left_out(meta, field_):
                    nested(call, path)
            return
        for field_, (call, path) in fields.items():
            if not isinstance(call, ast.Call) or _says(call, "write_only") or self._left_out(meta, field_):
                continue
            if tail(call.func) == "SerializerMethodField":
                named = call.args[0] if call.args else next(
                    (k.value for k in call.keywords if k.arg == "method_name"), None)
                lead(named.value if isinstance(named, ast.Constant) else f"get_{field_}")
                continue
            nested(call, path)

    def _related(self, key: Key, name: str, step: Step) -> None:
        """The relations of a model among the fields of its form or
        serializer: rows to choose from, and tables that only join."""
        form = key[0].startswith("django/")
        asks, writes, tells = (("_clean_fields", "_options", "_check_made"), ("_save_m2m", "_save_made"), ()) if form else (
            ("to_internal_value",), ("create", "update"), ("to_representation",))
        if name not in (*asks, *writes, *tells):
            return
        project = self.project
        owners = [owner for owner in project.bases(key[2][:2])[0] if owner[0] not in project.outside]
        own = self._declared(owners)
        # A view may have a model and fields but no form.
        view = "ModelFormMixin." in project.qualname(key)
        meta = own if view else self._meta(owners)
        given = meta.get("model") or view and meta.get("queryset")
        if not given or view and ("fields" not in meta or "form_class" in meta or any(
                "get_form_class" in project.class_of(owner).methods for owner in owners)):
            return
        models = {v.key for v in project.eval(*given) if project.is_class(v) or v.kind == "rows"}
        for model in sorted(models) if name == "_check_made" else ():
            if clean := project.method(model, "clean"):
                self._lead(step, project.bind(Value("instance", *model), clean), 0, CALL)
        for model in sorted(models & self.models.keys()) if name == "_save_made" else ():
            if not project.method(model, "save"):
                self._use(step, 0, WRITE, self.models[model].name)
            self._written(step, 0, Value("instance", *model), model, "create")
        for one in project.relations:
            if one.model not in models or one.to not in self.models or self._left_out(meta, one.field) \
                    or not view and one.field in own and (name not in writes or not isinstance(
                        call := own[one.field][0], ast.Call) or _says(call, "read_only")):
                continue
            if not form and name not in tells and one.field not in own and (
                    self._only_read(meta, one.field) or any(k.arg == "through" for k in one.call.keywords)):
                continue  # rows of a model of its own are not written along
            many = one.kind == "ManyToManyField"
            if name in asks or name in tells and many:
                self._use(step, 0, READ, self.models[one.to].name)
            if many and name not in asks:
                for table in self._between(one):
                    self._use(step, 0, WRITE if name in writes else READ, table)

    def _between(self, one: Relation) -> set[str]:
        """The table that joins the two ends of a ManyToManyField."""
        through = next((k.value for k in one.call.keywords if k.arg == "through"), None)
        if through is not None:
            return {self.models[key].name for key in self.project.model_named(through, one.path, one.model)
                    if key in self.models}
        return {self._joined_by(one.call, one.path, one.model, one.field)} if one.model in self.models else set()

    def _joined_by(self, call: ast.Call, path: str, model: Key, field_: str) -> str:
        """The table Django makes for a ManyToManyField."""
        named = next((k.value for k in call.keywords if k.arg == "db_table"), None)
        if named is None or isinstance(named, ast.Constant) and named.value is None:
            return f"{self.models[model].name}_{field_}"
        texts = self.project.texts(named, path)
        return texts[0].replace(HOLE, DYNAMIC) if texts else DYNAMIC

    def _cleaned(self, key: Key, name: str, step: Step) -> None:
        """``clean_<field>``, and the rows a field may choose from."""
        project = self.project
        owners = [owner for owner in project.bases(key[2][:2])[0] if owner[0] not in project.outside]
        value = Value("instance", *key[2][:2], made=key[2][2])
        fields, meta = self._declared(owners), self._meta(owners)
        for method in dict.fromkeys(m for owner in owners for m in project.class_of(owner).methods):
            cleaned = method.removeprefix("clean_")
            if method.startswith("clean_") and name == "_clean_fields" and (
                    cleaned in fields or not self._left_out(meta, cleaned)):
                for found in project.attribute(value, method):
                    if project.is_function(found) and found.path not in project.outside:
                        self._lead(step, found.runs, 0, CALL)
        for call, path in fields.values():
            if isinstance(call, ast.Call) and tail(call.func) in ("ModelChoiceField", "ModelMultipleChoiceField"):
                for part in [*call.args[:1], *(k.value for k in call.keywords if k.arg == "queryset")]:
                    for table in self.tables(part, path):
                        self._use(step, 0, READ, table)

    def _declared(self, owners: list[Key]) -> dict[str, tuple[ast.expr, str]]:
        """The names a serializer has, the nearest class first, and the
        file of each. ``name = None`` takes away a field of a base."""
        found: dict[str, tuple[ast.expr, str]] = {}
        for owner in owners:
            for name, given in self.project.class_of(owner).attributes.items():
                if given[-1][0] is not None:
                    found.setdefault(name, (given[-1][0], owner[0]))
        return {name: (value, path) for name, (value, path) in found.items()
                if not (isinstance(value, ast.Constant) and value.value is None)}

    def _meta(self, owners: list[Key]) -> dict[str, tuple[ast.expr, str]]:
        """What the ``Meta`` of a serializer says."""
        for owner in owners:
            if (at := self.project.class_of(owner).methods.get("Meta")) is not None:
                return self._declared(self.project.bases((owner[0], at))[0])
        return {}

    def _left_out(self, meta: dict[str, tuple[ast.expr, str]], name: str) -> bool:
        """Whether a serializer of a model does without a field."""
        if "model" not in meta:
            return False
        names, whole = self._names(*meta["fields"]) if "fields" in meta else (set(), False)
        return whole and name not in names or "exclude" in meta and name in self._names(*meta["exclude"])[0]

    def _validated(self, fields: dict[str, tuple[ast.expr, str]], meta: dict[str, tuple[ast.expr, str]],
                   name: str) -> str | None:
        """How a serializer runs ``validate_<name>``: for a field that may
        be written. None if there is no such field, or it is only read."""
        project = self.project
        if self._left_out(meta, name):
            return None
        if name in fields:
            field_ = fields[name][0]
            if not isinstance(field_, ast.Call):
                return REFERENCE
            only = tail(field_.func) in ("SerializerMethodField", "ReadOnlyField") or _says(field_, "read_only")
            return None if only else CALL
        if "model" not in meta:
            return None  # only the fields written out
        if self._only_read(meta, name):
            return None
        if "fields" in meta and name in self._names(*meta["fields"])[0] or any(name in project.class_of(base).attributes
                                for model in project.eval(*meta["model"]) if project.is_class(model)
                                for base in project.bases(model.key)[0]):
            return CALL
        return REFERENCE

    def _only_read(self, meta: dict[str, tuple[ast.expr, str]], name: str) -> bool:
        """Whether the Meta of a serializer says so of a field that is
        not written out."""
        if "read_only_fields" in meta and name in self._names(*meta["read_only_fields"])[0]:
            return True
        extra = self.project.alias(*meta["extra_kwargs"])[0] if "extra_kwargs" in meta else None
        return any(isinstance(key, ast.Constant) and key.value == name and isinstance(options, ast.Dict)
                   and any(isinstance(k, ast.Constant) and k.value == "read_only"
                           and isinstance(v, ast.Constant) and v.value is True
                           for k, v in zip(options.keys, options.values))
                   for key, options in (zip(extra.keys, extra.values) if isinstance(extra, ast.Dict) else ()))

    def _names(self, node: ast.expr, path: str) -> tuple[set[str], bool]:
        """The names in a list, and whether those are all of them."""
        node, path = self.project.alias(node, path)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self._names(node.left, path), self._names(node.right, path)
            return left[0] | right[0], left[1] and right[1]
        if not isinstance(node, (ast.List, ast.Tuple)):
            return set(), False
        names = {part.value for part in node.elts if isinstance(part, ast.Constant)}
        return names, all(isinstance(part, ast.Constant) for part in node.elts)

    def _injected(self, arg: ast.arg, file, step: Step) -> None:
        path = file.path
        given = list(self.project.injected(arg, file))
        where = path
        if not given and arg.annotation is not None:
            # CurrentUser = Annotated[User, Depends(...)], perhaps elsewhere
            alias, where = self.project.alias(arg.annotation, path)
            if isinstance(alias, ast.Subscript) and tail(alias.value) == "Annotated" \
                    and isinstance(alias.slice, ast.Tuple):
                given = [part.args[0] if part.args else None for part in alias.slice.elts[1:]
                         if isinstance(part, ast.Call) and tail(part.func) in ("Depends", "Security")]
        for part in given:
            if part is None:
                values = {v._replace(kind="def") for v in
                          self.project.annotated(arg.annotation, path) if v.kind == "instance"
                          and v.path in self.project.files}
            else:
                values = self.project.eval(part, where)
            for value in values:
                for key in self._runs(value):
                    self._lead(step, key, arg.lineno, DEPENDS)

    @cached_property
    def _signals(self) -> dict[tuple[str, Key | None], list[Key]]:
        """Functions Django calls when a row of a model is saved or
        deleted, by the signal and the model; None for every model."""
        found = defaultdict(list)
        project = self.project

        def add(signals: ast.expr, call: ast.Call, path: str, functions: list[Key]) -> None:
            sender = next((k.value for k in call.keywords if k.arg == "sender"), None)
            senders = [None] if sender is None else project.model_named(sender, path, ("", -1))
            for part in signals.elts if isinstance(signals, (ast.List, ast.Tuple)) else [signals]:
                for key in senders:
                    found[tail(part), key] += functions

        for path, file in project.files.items() if project.settings else ():
            if is_test_path(path) or path in project.outside:
                continue
            for index, (_, node, _) in enumerate(file.definitions):
                for call in node.decorator_list:
                    if isinstance(call, ast.Call) and tail(call.func) == "receiver" and call.args:
                        add(call.args[0], call, path, [(path, index)])
            for call in file.calls:
                if isinstance(call.func, ast.Attribute) and call.func.attr == "connect" \
                        and tail(call.func.value) in _SIGNALS:
                    told = call.args[0] if call.args else next(
                        (k.value for k in call.keywords if k.arg == "receiver"), None)
                    add(call.func.value, call, path,
                        [v.key for v in project.eval(told, path) if project.is_function(v)])
        return found

    def _told(self, step: Step, line: int, model: Key, signals: Iterable[str], way: str = FRAMEWORK) -> None:
        for signal in signals:
            for key in (*self._signals.get((signal, model), ()), *self._signals.get((signal, None), ())):
                self._lead(step, key, line, way)

    def _written(self, step: Step, line: int, value: Value, model: Key, name: str) -> None:
        """What Django does along with writing rows of a model."""
        name = name.removeprefix("a")
        makes = name in ("create", "get_or_create", "update_or_create", "create_user", "create_superuser")
        if makes:
            if model[0] in self.project.files and (own := self.project.method(model, "save")):
                self._lead(step, self.project.bind(Value("instance", *value.key), own), line, FRAMEWORK)
                return  # which goes on to the one of Django, or does not
        if makes or name in ("save", "delete"):
            self._recorded(step, line, model)
        if makes or name == "save":
            self._told(step, line, model, ("pre_save", "post_save"))
        elif name == "delete":
            self._told(step, line, model, ("pre_delete", "post_delete"))
            self._deleted(step, line, model)

    def _recorded(self, step: Step, line: int, model: Key) -> None:
        """The table where ``HistoricalRecords()`` of simple_history keeps
        every version of a row."""
        for owner in self.project.bases(model)[0]:
            for given, _ in (pair for pairs in self.project.class_of(owner).attributes.values() for pair in pairs):
                if isinstance(given, ast.Call) and tail(given.func) == "HistoricalRecords":
                    named = next((k.value for k in given.keywords if k.arg == "table_name"), None)
                    texts = self.project.texts(named, owner[0]) if named is not None else [
                        f"{app_of(model[0])}_historical{self.models[model].model.rpartition('.')[2].lower()}"]
                    for text in texts or [DYNAMIC]:
                        self._use(step, line, WRITE, text.replace(HOLE, DYNAMIC))
                    return  # the nearest one

    def _deleted(self, step: Step, line: int, model: Key) -> None:
        """Rows of other models that go, or change, with those deleted."""
        waiting, seen = [model], {model}
        while waiting:
            gone = waiting.pop()
            name = self.models[gone].name
            if gone in self.users:
                for field_ in USER_RELATIONS:
                    self._use(step, line, WRITE, f"{name}_{field_}")
            for one in self.project.relations:
                if one.model not in self.models:
                    continue
                table = self.models[one.model].name
                if one.kind == "ManyToManyField":
                    if gone in (one.model, one.to) and not any(k.arg == "through" for k in one.call.keywords):
                        self._use(step, line, WRITE, self._joined_by(one.call, one.path, one.model, one.field))
                    continue  # else rows of a model of its own
                if one.to != gone:
                    continue
                rule = next((k.value for k in one.call.keywords if k.arg == "on_delete"),
                            one.call.args[1] if len(one.call.args) > 1 else ast.Name("CASCADE"))
                rule = tail(rule.func if isinstance(rule, ast.Call) else rule)
                if rule in ("PROTECT", "RESTRICT"):
                    self._use(step, line, READ, table)
                elif rule != "DO_NOTHING":
                    self._use(step, line, WRITE, table)
                    if rule == "CASCADE" and one.model not in seen:
                        seen.add(one.model)
                        waiting.append(one.model)
                        self._told(step, line, one.model, ("pre_delete", "post_delete"), REFERENCE)
                        self._recorded(step, line, one.model)

    def _decorator(self, node: ast.expr, path: str, step: Step) -> None:
        if isinstance(node, ast.Call) and tail(node.func) == "method_decorator" and node.args \
                and not any(k.arg == "name" for k in node.keywords):
            for part in node.args[0].elts if isinstance(node.args[0], (ast.List, ast.Tuple)) else node.args[:1]:
                self._decorator(part, path, step)
            return
        for part in ast.walk(node):
            if isinstance(part, ast.Call) and tail(part.func) in ("Depends", "Security") and part.args:
                for value in self.project.eval(part.args[0], path):
                    for key in self._runs(value):
                        self._lead(step, key, part.lineno, DEPENDS)
        for key in self.project.asked(node, path):
            self._lead(step, key, node.lineno, DECORATOR)
        called = node.func if isinstance(node, ast.Call) else node
        for value in self.project.eval(called, path):
            keys = self._runs(value)
            # What a decorator returns runs in place of the function;
            # @name(...) first returns the decorator.
            for _ in range(2 if isinstance(node, ast.Call) else 1):
                keys += [v.key for key in keys for v in self.project.returns(key)
                         if self.project.is_function(v) and v.key not in keys]
            for key in keys:
                self._lead(step, key, node.lineno, DECORATOR)

    def _runs(self, value: Value) -> list[Key]:
        """The functions of the project that calling a value runs."""
        project = self.project
        if project.is_function(value):
            return [value.runs]
        if project.is_class(value):
            return [key for name in ("__init__", "__post_init__")
                    if (key := project.method(value.key, name))]
        if value.kind == "instance" and value.path in project.files:
            return [project.bind(value, key)] if (key := project.method(value.key, "__call__")) else []
        return []

    def _call(self, node: ast.Call, path: str, step: Step) -> None:
        project = self.project
        name, line = tail(node.func), node.func.end_lineno
        for page in project.pages.rendered(node, path):
            for method in (RENDER, BLOCKS):  # as what it extends says, if that is there
                if key := project.method(page.key, method):
                    self._lead(step, project.bind(page, key), line, CALL)
                    break
        if path in project.pages:
            for value in project.pages.runs(node, path):
                self._lead(step, value.runs, line, CALL)
        for key, way in self.entries.posted.get(node, ()):
            self._lead(step, key, line, way)
        values = project.eval(node.func, path)
        for value in values:
            for key in self._runs(value):
                self._lead(step, key, line, CALL, self._skips(node, value, key, path))
                for other in self._overrides(key):
                    self._lead(step, other, line, OVERRIDE)
        if name == "setattr" and not values and len(node.args) == 3 and not self.making:
            self._changed(node.args[0], line, path, step)
        method = isinstance(node.func, ast.Attribute)
        uses = self.uses
        self._orm(node, name, values, path, step)
        if name in _SQL_CALLS and not any(project.is_function(v) for v in values):
            self._sql(node, name, line, path, step)
        elif not method and not values and name in project.callable_names and any(
                isinstance(b, str) for b in project.files[path].names.bindings(node.func)):
            # Imported from a module that makes its names at run time.
            step.unknown.append((line, f"{name}()", False))
        elif method and name in project.callable_names and all(
                # Something another package made, which may hand back
                # what the project gave it: auth.current_user().revoke()
                v.kind == "ext" and v.name.count("()") > 1 and v.package not in _ORM
                and name not in _COMMON for v in values) \
                and not name.startswith("__") and self.uses == uses \
                and not self._is_plain(node.func.value):
            step.unknown.append((line, f"{ast.unparse(node.func)[:80]}()", name in _COMMON))

    def _skips(self, call: ast.Call, value: Value, key: Key, path: str) -> frozenset[int]:
        _, function, in_class = self.project.files[key[0]].definitions[key[1]]
        if function.name == "__post_init__":
            return frozenset()  # a dataclass hands on only its InitVar fields
        kinds = {tail(d) for d in function.decorator_list}
        bound = in_class and "staticmethod" not in kinds
        if bound and "classmethod" not in kinds and self.project.is_function(value):
            if not isinstance(call.func, ast.Attribute):
                return frozenset()  # save = post.save or Post.save: not told apart
            # Post.save(post) names all its arguments, post.save() does not.
            bound = not any(self.project.is_class(v)
                            for v in self.project.eval(call.func.value, path))
        return skipped(call, function, bound, self._same)

    def _same(self, one: str, other: str) -> bool | None:
        """Whether two members, ``Mode.FAST`` and ``Mode.SAFE``, have one
        value; None unless one class has each name and gives constants."""
        values = []
        for member in (one, other):
            owner, _, name = member.partition(".")
            if len(found := self.classes.get(owner, ())) != 1:
                return None
            given = self.project.class_of(found[0]).attributes.get(name, ())
            values.append(given[0][0].value if len(given) == 1
                          and isinstance(given[0][0], ast.Constant) else ast)
        return True if one == other else None if ast in values else values[0] == values[1]

    @staticmethod
    def _is_plain(node: ast.expr) -> bool:
        """Text, lists and the like: their methods are Python's own."""
        return isinstance(node, (ast.Constant, ast.JoinedStr, ast.Dict, ast.List, ast.Set,
                                 ast.ListComp, ast.DictComp))

    def _overrides(self, key: Key) -> list[Key]:
        """What subclasses have for a method that is only declared."""
        qualname, node, in_class = self.project.files[key[0]].definitions[key[1]]
        if not in_class or not _is_abstract(node):
            return []
        if len(key) > 2 and key[2][2]:
            return []  # the class of the object is known
        owner = key[0], self.project.files[key[0]].top[qualname.rpartition(".")[0]]
        return sorted({(path, methods[node.name]) for path, index in
                       self.project.subclasses.get(owner, ()) if node.name in
                       (methods := self.project.class_of((path, index)).methods)})

    def _orm(self, node: ast.Call, name: str, values: frozenset, path: str, step: Step) -> None:
        line = node.func.end_lineno
        given = [*node.args, *(k.value for k in node.keywords)]
        if name == "options" and (chosen := self._chosen(node)):
            for part in _chain(node):
                self.chosen[part] = self.chosen.get(part, set()) | chosen
        outside = [v for v in values if v.kind == "ext"]
        base = node.func.value if isinstance(node.func, ast.Attribute) else None
        # select(...) as imported, or db.select(...) of Flask-SQLAlchemy
        if name in _STATEMENTS and any(v.package in _ORM and "()" not in v.name.replace(
                "SQLAlchemy()", "") for v in outside):
            # select(func.count(User.id)); others name their table first.
            parts = [part for arg in given for part in ast.walk(arg)
                     if isinstance(part, (ast.Name, ast.Attribute))] \
                if name == "select" else given[:1]
            for part in parts:
                for table in self.tables(part, path):
                    # update(Child) is about its own table, not that of its parent.
                    self._use(step, line, _STATEMENTS[name], table, alone=_STATEMENTS[name] == WRITE)
            if name == "select" and node not in self.rowless:
                self._whole(node, given, path, line, step)
            return
        if name in _LOADING:
            # selectinload(User.posts).joinedload(Post.tags)
            loaders = [c for c in _chain(node) if tail(c.func) in _LOADING]
            # What is behind a query that may not be sent may not be read either.
            how = MENTION if any(_LOADING[tail(c.func)] == MENTION for c in loaders) else READ
            if any(v.package in _ORM for v in self.project.eval(loaders[-1].func, path) if v.kind == "ext"):
                for part in node.args[:1]:
                    for table in self._joining(part, path):
                        self._use(step, line, how, table)
                    for value in self.project.eval(part, path):
                        if value.kind in ("instance", "rows") and (key := self.model(value)):
                            self._use(step, line, how, self.models[key].name)
                            self._with_rows(step, line, how, key)
                return
        if name in ("get_object_or_404", "get_list_or_404", "aget_object_or_404") and node.args:
            for table in self.tables(node.args[0], path):
                self._use(step, line, READ, table)
            return
        if base is None:
            return
        for table in self._joining(base, path):
            self._use(step, line, WRITE if name in _JOINING else READ, table)
            if name in _JOINING:
                return  # the rows at both ends stay as they are
        if any(tail(c.func) in _LOADING for c in _chain(base)):
            return  # .options(...), .load_only(...)
        bases = self.project.eval(base, path)
        if name in _PERMITTING and self.users & {v.key for v in bases if v.kind == "instance"}:
            self._permitted(step, line, "has_perm" if name == "has_perms" else name)
        for value in bases:
            model = self.model(value)
            if value.kind == "rows" and model and not any(
                    self.project.is_function(v) for v in values):
                # Post.objects.filter(...).delete() and delete(Post).where(...)
                chain = list(_chain(base))
                if name in _WRITING:
                    self.written.update(chain)
                elif node in self.written or any(tail(c.func) in _WRITING for c in chain):
                    continue
                self._use(step, line, WRITE if name in _WRITING else READ, self.models[model].name,
                          alone=name in _WRITING and not self._is_django(model))
                if name in _NO_ROWS:
                    self.rowless.update(chain)
                elif node not in self.rowless and name not in _WRITING \
                        and not any(tail(c.func) in _NO_ROWS for c in chain) and not (
                            # query(func.count(Post)).scalar()
                            name == "scalar" and any(isinstance(part, ast.Call) for c in chain for part in c.args
                                                     if tail(c.func) in ("query", "select"))):
                    self._with_rows(step, line, READ, model, chosen=self._chosen(node))
                if name in _WRITING and self._is_django(model):
                    self._written(step, line, value, model, name)
                for part in given:  # .join(Other)
                    if name in ("join", "outerjoin", "select_from", "add_entity"):
                        for table in self.tables(part, path):
                            self._use(step, line, READ, table)
            elif value.kind in ("instance", "super") and name in _SAVING \
                    and not any(self.project.is_function(v) for v in values):
                key = self.model(value._replace(kind="instance"))
                if key is None and value.kind == "super" and self.project.me:
                    value = Value("super", *self.project.me[:2])  # an abstract model has no table of its own
                    key = self.model(value._replace(kind="instance"))
                if key and self._is_django(key):
                    self._use(step, line, WRITE, self.models[key].name)
                    self._written(step, line, value, key, name)
            elif table := self.made_table(value):
                if name in _STATEMENTS:
                    self._use(step, line, _STATEMENTS[name], table)
        how = WRITE if name in _SESSION_WRITES else READ if name in _SESSION_READS else None
        if how and not any(self.project.is_function(v) for v in values) and (
                _SESSION_RE.search(ast.unparse(base).lower())
                or any(v.package in _ORM for v in bases if v.kind == "ext")):
            for part in given:
                for table in self.tables(part, path):
                    self._use(step, line, how, table)
            if how == READ and node not in self.rowless:
                self._whole(node, given, path, line, step)

    def _whole(self, node: ast.Call, given: list[ast.expr], path: str, line: int, step: Step) -> None:
        """Models that are asked for as they are, not by a column."""
        for part in given:
            for value in self.project.eval(part, path):
                if value.kind in ("def", "instance") and (model := self.model(value)):
                    self._with_rows(step, line, READ, model, chosen=self._chosen(node))

    def _asked(self, step: Step, line: int, name: str) -> bool:
        """What the backends in the settings run to answer something;
        whether the one that Django has answers too."""
        project = self.project
        usual = not (project.settings and project.settings.backends)
        for backend in project.settings.backends if project.settings else ():
            classes = [v.key for v in project.lookup(backend, "") if project.is_class(v)]
            usual |= not classes
            for key in classes:
                method = project.method(key, name)
                usual |= not method if name == "get_user" else any(base.startswith("django.contrib.auth.backends.")
                             and not base.endswith(".BaseBackend") for base in project.bases(key)[1])
                if method:
                    self._lead(step, project.bind(Value("instance", *key), method), line, FRAMEWORK)
        return usual

    def _permitted(self, step: Step, line: int, name: str) -> None:
        """What is asked whether a user may do something."""
        for table in self._permissions() if self._asked(step, line, name) else ():
            self._use(step, line, READ, table)

    def _permissions(self) -> list[str]:
        """The tables Django keeps what a user may do in."""
        return ["auth_permission", "auth_group", "auth_group_permissions", *(
            f"{self.models[key].name}_{name}" for key in self.users if key in self.models for name in USER_RELATIONS)]

    def _joining(self, node: ast.expr, path: str) -> set[str]:
        """Tables that only join two others, behind ``user.followers``
        or a ManyToManyField."""
        found = set()
        if not isinstance(node, ast.Attribute):
            return found
        for value in self.project.eval(node.value, path):
            if not (model := self.model(value)) or value.kind != "instance" and (
                    not self.project.is_class(value) or self._is_django(model)):
                continue
            if node.attr in USER_RELATIONS and value.key in self.users:
                found.add(f"{self.models[model].name}_{node.attr}")
            for key in self.project.bases(value.key)[0] or [value.key]:
                if one := self.project.joined.get((key, node.attr)):
                    found |= self._between(one)
            if value.path not in self.project.files:
                continue
            if node.attr.endswith("_set"):
                found |= self._joined_from(value.key, node.attr[:-4])
            for owner in self.project.bases(value.key)[0]:
                for given, _ in self.project.class_of(owner).attributes.get(node.attr, ()):
                    if not isinstance(given, ast.Call):
                        continue
                    if joining := self._secondary(given, owner[0], owner):
                        found |= joining
                    elif tail(given.func) == "ManyToManyField" and not any(k.arg == "through" for k in given.keywords):
                        found.add(self._joined_by(given, owner[0], model, node.attr))
        return found

    def _secondary(self, relation: ast.Call, path: str, owner: Key) -> set[str]:
        """The table a ``relationship`` names to join its two ends."""
        kind, named = next(((k.arg, k.value) for k in relation.keywords
                            if k.arg in ("secondary", "through", "link_model")), ("", None))
        if named is None:
            return set()
        found = self.tables(named, path)
        if isinstance(named, ast.Constant) and isinstance(named.value, str) and not found:
            # Django names a model, SQLAlchemy a table.
            return {named.value} if kind == "secondary" else {
                self.models[key].name for key in self.project.model_named(named, path, owner) if key in self.models}
        # followers = relationship(secondary=followers): the
        # name outside the class, not the one just made.
        if isinstance(named, ast.Name):
            found |= {table for v in self.project.member(path, named.id)
                      if (table := self.made_table(v))}
        return found

    def _joined_from(self, key: Key, name: str) -> set[str]:
        """The same from the other end: ``check.channel_set``."""
        found = set()
        for other, table in self.models.items():
            if other[0] in self.project.files and table.model.lower() == name:
                for field, given in self.project.class_of(other).attributes.items():
                    found |= {self._joined_by(call, other[0], other, field) for call, _ in given
                              if isinstance(call, ast.Call) and tail(call.func) == "ManyToManyField"
                              and call.args and key in self.project.model_named(call.args[0], other[0], other)}
        return found

    def _is_django(self, key: Key) -> bool:
        return key[0] not in self.project.files or any(
            base.startswith("django.") for base in self.project.bases(key)[1])

    def _sql(self, node: ast.Call, name: str, line: int, path: str, step: Step) -> None:
        given = node.args[0] if node.args else next(
            (k.value for k in node.keywords if k.arg in ("sql", "query", "statement")), None)
        texts = self.project.texts(given, path) or []
        found = [text for text in texts if looks_like_sql(text)]
        for text in found:
            shown = text.replace(HOLE, DYNAMIC).strip()
            if (line, shown) not in step.sql:
                step.sql.append((line, shown[:_SHOWN_SQL]))
            for table, how in tables_in(text):
                self._use(step, line, how, table, "sql")
        if not found and name.startswith("execute") and given is not None:
            # A query built from models has said its tables already.
            values = self.project.eval(given, path)
            if not values and not (
                    texts and not any(HOLE in t for t in texts)):
                step.unknown.append((line, f"{ast.unparse(node.func)[:60]}(…) 的 SQL 要运行时才知道", False))

    def _name(self, node: ast.expr, path: str, step: Step, called: bool) -> None:
        project = self.project
        if isinstance(node, ast.Attribute):
            if node.attr == "user" and tail(node.value) == "request" and project.settings \
                    and project.settings.signs_in:
                # Looked up when it is first used.
                for value in project.eval(node, path) if self._asked(step, node.end_lineno, "get_user") else ():
                    if value.key in self.users and value.key in self.models:
                        self._use(step, node.end_lineno, READ, self.models[value.key].name)
            for value in project.eval(node.value, path):
                if path in project.pages and not called and not node.attr.startswith("block "):
                    for found in project.attribute(value, node.attr):  # called without brackets
                        if project.is_function(found) and not project.is_property(found.key) \
                                and project.pages.calls(found):
                            self._lead(step, found.runs, node.end_lineno, CALL)
                if node.attr in SENDING | PREPARING and (
                        task := task_of(project, self.entries.tasks, value)):
                    self._lead(step, task, node.end_lineno, ASYNC if node.attr in SENDING
                               or self.submits else PREPARED)
                if value.kind != "instance" or value.path not in project.files:
                    continue
                key = project.method(value.key, node.attr)
                if key and project.is_property(key):
                    key = project.bind(value, key)
                    self._lead(step, key, node.end_lineno, CALL)
                    for other in self._overrides(key):
                        self._lead(step, other, node.end_lineno, OVERRIDE)
                # post.author: may load a row of the other table
                elif not called and self.model(value):
                    for other in project.eval(node, path):
                        if other.kind in ("instance", "rows") and (model := self.model(other)):
                            self._use(step, node.end_lineno, MENTION, self.models[model].name)
        for value in project.eval(node, path):
            if not called and project.is_function(value) \
                    and not project.is_property(value.key):
                self._lead(step, value.key, node.end_lineno, REFERENCE)
            elif value.kind in ("def", "ext"):
                if model := self.model(value):
                    self._use(step, node.end_lineno, MENTION, self.models[model].name)
                elif table := self.made_table(value):
                    self._use(step, node.end_lineno, MENTION, table)

    def _stored(self, node: ast.Attribute, path: str, step: Step, function: ast.AST) -> None:
        """``user.name = x``: SQLAlchemy writes it at the next commit."""
        if getattr(function, "name", "") == "__init__":
            return
        self._changed(node.value, node.lineno, path, step)

    def _changed(self, node: ast.expr, line: int, path: str, step: Step) -> None:
        for value in self.project.eval(node, path):
            if value.kind == "instance" and (key := self.model(value)) \
                    and not self._is_django(key):
                self._use(step, line, WRITE, self.models[key].name)


def _chain(node: ast.expr) -> Iterator[ast.Call]:
    """The calls a method is called on the result of."""
    while isinstance(node, (ast.Call, ast.Attribute, ast.Await)):
        if isinstance(node, ast.Call):
            yield node
        node = node.func if isinstance(node, ast.Call) else node.value


def _is_abstract(node: ast.AST) -> bool:
    if any(ast.unparse(d).endswith("abstractmethod") for d in getattr(node, "decorator_list", ())):
        return True
    body = [part for part in getattr(node, "body", ()) if not (
        isinstance(part, ast.Expr) and isinstance(part.value, ast.Constant))]
    return not body or len(body) == 1 and isinstance(body[0], ast.Raise) \
        and "NotImplemented" in ast.unparse(body[0])


# --- the whole ----------------------------------------------------------------

def _texts(snapshot: Snapshot) -> tuple[dict[str, str], dict[str, str]]:
    texts, copies = {}, {}
    for status in ("ok", "error"):
        for row in snapshot.files(status):
            if row["language"] == "python":
                texts[row["path"]] = "\n".join(snapshot.lines(row["path"]))
    for row in snapshot.files("ignored"):
        if row["language"] == "python" and row["reason"] == "duplicate":
            copies[row["path"]] = row["detail"]
    return texts, copies


def build_chains(snapshot: Snapshot) -> dict:
    """Everything the page and the queries need, ready for JSON."""
    texts, copies = _texts(snapshot)
    data = chains_of(texts, copies, {
        row["path"]: "\n".join(snapshot.lines(row["path"])) for row in snapshot.files("unsupported")
        if is_template(row["path"]) and row["reason"] == "file-type"})
    enabled = {*snapshot.info["languages"]}
    sent = _add_scripts(data, snapshot) if {*SCRIPTS} & enabled else None
    if "java" in enabled:
        _add_java(data, snapshot)
    if sent is not None:
        connect(data, *sent, snapshot.lines)
    return data | {
        "incomplete": incomplete(data), "not_enabled": _not_enabled(data, snapshot),
        "repo": snapshot.info["repo"], "commit": snapshot.info["commit"],
        "root": "" if snapshot.info["root"] == "." else snapshot.info["root"]}


def _not_enabled(data: dict, snapshot: Snapshot) -> list[str]:
    """Languages that may hold more to start from. Some JavaScript is
    in most Python projects, for their pages."""
    names = {row["language"] for row in snapshot.files("unsupported")
             if row["reason"] == "language-disabled" and not is_test_path(row["path"])}
    return [name for name in (*SCRIPTS, "java") if name in names and (name != "javascript" or not data["routes"])]


def _add_scripts(data: dict, snapshot: Snapshot) -> tuple[dict[int, list[dict]], dict[str, set[str]]]:
    """The chains of JavaScript and TypeScript, after those of Python;
    gives the requests that steps send, and the addresses by file."""
    from .tschain import script_chains  # needs the names above

    modules, settings = snapshot.scripts()
    rows = [row for status in ("ok", "error", "ignored") for row in snapshot.files(status)
            if row["language"] in SCRIPTS]
    copies = {row["path"]: row["detail"] for row in rows if row["reason"] == "duplicate"}
    found = script_chains(modules, settings, copies,
                          {path: snapshot.lines(path) for path in modules})
    start = _add(data, found)
    data["unread"] += sorted(row["path"] for row in rows if row["path"] not in modules
                             and row["reason"] != "duplicate" and row["status"] == "error")
    return {at + start: requests for at, requests in found["sent"].items()}, found["asked"]


def _add_java(data: dict, snapshot: Snapshot) -> None:
    """The chains of Java, after those of other languages."""
    from .javachain import java_chains  # needs the names above

    modules, settings = snapshot.java()
    found = java_chains(modules, settings, _LinesOf(snapshot))
    _add(data, found)
    data["unsupported"] += found["unsupported"]
    data["frameworks"] = sorted({*data["frameworks"], *found["frameworks"]})
    data["unread"] += sorted(row["path"] for row in snapshot.files("error")
                             if row["language"] == "java" and row["path"] not in modules)


class _LinesOf(dict):
    """The lines of files, each read when it is asked for."""

    def __init__(self, snapshot: Snapshot) -> None:
        super().__init__()
        self._snapshot = snapshot

    def get(self, path: str, default: object = None) -> list[str]:
        if path not in self:
            self[path] = self._snapshot.lines(path)
        return self[path]


def _add(data: dict, found: dict) -> int:
    """Puts the chains of a language after what is there; gives the number
    of its first step."""
    start = len(data["steps"])
    for route in found["routes"]:
        route["handler"] = None if route["handler"] is None else route["handler"] + start
    for item in [a for route in found["routes"] for a in route["around"]] \
            + [c for step in found["steps"] for c in step["calls"]]:
        item["to"] += start
    data["routes"] += found["routes"]
    data["steps"] += found["steps"]
    for name, table in found["tables"].items():
        if name not in data["tables"] or table.path and not data["tables"][name]["path"]:
            data["tables"][name] = _table(name, {name: table})
    data["tables"] = dict(sorted(data["tables"].items()))
    data["unclear"] += [list(place) for place in found["unclear"]]
    return start


def chains_of(texts: dict[str, str], copies: dict[str, str] | None = None,
              templates: dict[str, str] | None = None) -> dict:
    project = Project(texts, copies, templates)
    texts = texts | (templates or {})
    routes, unclear = find_routes(project, is_test_path)
    entries = find_entries(project, is_test_path)
    routes += entries.routes
    unclear = sorted({*unclear, *entries.unclear})
    reader = _Reader(project, entries)
    steps: dict[Key, Step] = {}

    def follow(waiting: deque[Key]) -> None:
        while waiting:
            key = waiting.popleft()
            if key in steps:
                continue
            steps[key] = step = reader.read(key)
            if isinstance(project.node(key), ast.ClassDef):  # a view answering through its methods
                for index in project.class_of(key).methods.values():
                    if isinstance(project.node((key[0], index)), FUNCTIONS):
                        reader._lead(step, (key[0], index), project.node((key[0], index)).lineno,
                                     REFERENCE)
            if key[0] in project.outside:
                reader.fields(key, step)
            waiting += step.calls

    follow(deque(key for route in routes for key in (
        *([route.handler] if route.handler else ()), *route.first,
        *(key for key, _, _ in (*route.before, *route.around, *route.through)))))
    for route in routes:
        _hooked(project, route, steps)
    follow(deque(key for route in routes for key, _, _ in (*route.around, *route.perhaps)))
    if project.outside:
        steps = _folded(project, routes, steps)
    steps, same = _merged(steps)
    number = {key: i for i, key in enumerate(steps)}
    number |= {key: number[other] for key, other in same.items()}
    tables: dict[str, Table] = {}
    for table in reader.models.values():
        if table.name not in tables or table.path and not tables[table.name].path:
            tables[table.name] = table
    used = {a.table for step in steps.values() for a in step.accesses}
    return {
        "routes": [_route(route, number) for route in routes],
        "steps": [_step(project, texts, key, steps, number) for key in steps],
        "tables": {name: _table(name, tables) for name in sorted(used)},
        "unclear": [list(place) for place in unclear],
        "unsupported": unsupported(project, is_test_path),
        "frameworks": without_any(project, is_test_path),
        "unread": sorted(project.unread),
    }


def _says(call: ast.Call, name: str) -> bool:
    """Whether a call is given ``name=True``."""
    return any(k.arg == name and isinstance(k.value, ast.Constant) and k.value.value is True for k in call.keywords)


# What a project may put in place of the classes a view names.
_CHOSEN = {"check_permissions": "get_permissions", "check_object_permissions": "get_permissions",
           "perform_authentication": "get_authenticators", "check_throttles": "get_throttles"}


def _hooked(project: Project, route: Route, steps: dict[Key, Step]) -> None:
    """What a framework runs around the handler of an endpoint: the
    functions of the project it calls first, and those hooks whose method
    of the framework is reached."""
    ran: dict[str, bool] = {}
    before: dict[Key, bool] = {}
    # Whether a step is certain, and whether the framework itself runs it.
    work, seen = [(key, True, True) for key in route.first], set()
    if not work:
        return
    if route.handler:
        work.append((route.handler, True, False))
    while work:
        key, sure, first = work.pop()
        if (key, sure, first) in seen:
            continue
        seen.add((key, sure, first))
        if key[0] in project.outside:
            name = project.qualname(key).rpartition(".")[2]
            ran[name] = ran.get(name, False) or sure
        elif first:
            before[key] = before.get(key, False) or sure
            first = False
        work += [(to, sure and way in SURE, first) for to, (_, way) in steps[key].calls.items()]
    for key, sure in sorted(before.items(), key=lambda item: item[0][:2]):
        (route.around if sure else route.perhaps).append((key, project.node(key).lineno, key[0]))
    asked = set()
    for trigger, place in route.hooks:
        if trigger in ran:
            # A get_permissions of the project may choose others.
            sure = ran[trigger] and (trigger not in _CHOSEN or ran.get(_CHOSEN[trigger], False))
            if trigger == "perform_authentication":  # the first that knows the user is enough
                sure = sure and trigger not in asked
            asked.add(trigger)
            (route.around if sure else route.perhaps).append(place)


def _folded(project: Project, routes: list[Route], steps: dict[Key, Step]) -> dict[Key, Step]:
    """Without the steps of a framework: what they lead to is done by
    whatever called them. An endpoint the framework answers alone is
    answered by the class of the project."""
    outside = project.outside

    def inside(step: Step, start: Key, line: int, way: str,
               doing: Callable[[Key], set[str]], without: frozenset[int] = frozenset()) -> None:
        """Takes over what ``start`` leads to, all of it at one line;
        not from its lines ``without``: ``form.save(commit=False)``."""
        work, seen = [(start, way in SURE)], set()
        while work:
            key, sure = work.pop()
            if (key, sure) in seen or (key, True) in seen:
                continue
            seen.add((key, sure))
            for a in steps[key].accesses:
                if key == start and a.lines <= without:
                    continue
                how = a.how if sure else MENTION
                old = next((b for b in step.accesses if (b.table, b.how) == (a.table, how)), None)
                if old is None:
                    step.accesses.append(old := Access(line, how, a.table, a.by))
                old.lines.add(line)
            name = project.qualname(key).rpartition(".")[2]
            for to, (at, how) in steps[key].calls.items():
                if key == start and {*steps[key].sites.get(to, (at,))} <= without:
                    continue
                certain = sure and how in SURE
                target = project.qualname(to).rpartition(".")[2]
                does = doing(key[2][:2] if len(key) > 2 else key[:2]) if name == "save" else {target}
                if target in ("create", "update") and target not in does:
                    if does:
                        continue
                    certain = False  # it is one of the two
                if to[0] in outside:
                    work.append((to, certain))
                    continue
                old = step.calls.get(to)
                if old is None or old[1] not in SURE and certain:
                    step.calls[to] = line, FRAMEWORK if certain else REFERENCE
                if certain:
                    # The lines that no call of the framework runs.
                    sites, known = step.sites.setdefault(to, {}), steps[key].sites.get(to, {}).values()
                    skips = frozenset.intersection(*map(frozenset, known)) if known else frozenset()
                    sites[line] = sites.get(line, skips) & skips

    def purpose(key: Key) -> Callable[[Key], set[str]]:
        """Whether a function has a serializer create or update, by what
        it gives one of this class, or else by its own name; nothing if
        neither tells."""
        given: dict[Key | None, set[str]] = defaultdict(set)
        with project.running_for(key[2] if key[0] not in outside and len(key) > 2 else ()):
            for call in ast.walk(project.node(key)) if key[0] not in outside else ():
                if not isinstance(call, ast.Call) or not any(k.arg == "data" for k in call.keywords):
                    continue
                row = call.args[0] if call.args else next(
                    (k.value for k in call.keywords if k.arg == "instance"), ast.Constant(None))
                does = "create" if isinstance(row, ast.Constant) and row.value is None else "update"
                if tail(call.func) == "get_serializer":
                    given[None].add(does)
                    continue
                for value in project.eval(call, key[0]):
                    if value.kind == "instance" and value.path in project.files:
                        given[value.key].add(does)
        name = project.qualname(key).rpartition(".")[2].removeprefix("perform_").removeprefix("partial_")
        name = {"post": "create", "put": "update", "patch": "update"}.get(name, name)
        named = {name} & {"create", "update"}
        return lambda serializer: given.get(serializer) or given.get(None) or named

    def tidy(step: Step) -> Step:
        named = {a.table for a in step.accesses if a.how != MENTION}
        step.accesses = sorted((a for a in step.accesses if a.how != MENTION or a.table not in named),
                               key=lambda a: a.line)
        return step

    found = {}
    for key, step in steps.items():
        if key[0] not in outside:
            for to in [to for to in step.calls if to[0] in outside]:
                line, way = step.calls.pop(to)
                skips = [*step.sites.pop(to, {}).values()]
                inside(step, to, line, way, purpose(key), frozenset.intersection(*skips) if skips else frozenset())
            step.calls.pop(key, None)
            found[key] = tidy(step)
    homes: dict[tuple, Key | None] = {}
    for route in routes:
        # What the framework itself does before the handler, as for the
        # user of a request, is told of the class of the view.
        starts = [(key, CALL) for key in route.first] + [
            (key, way) for places, way in ((route.around, CALL), (route.perhaps, REFERENCE))
            for key, _, _ in places if key[0] in outside]
        for places in (route.around, route.perhaps):
            places[:] = [place for place in places if place[0][0] not in outside]
        if starts and (home := route.home or route.handler) and home[0] not in outside:
            at = (home[:2], tuple(starts))
            if at not in homes:
                step = Step()
                for i, (key, way) in enumerate(starts):
                    if key[0] in outside:
                        inside(step, key, project.node(home).lineno, way, purpose(key))
                    if i < len(route.first):  # _hooked has listed the functions these lead to
                        step.calls, step.sites = {}, {}
                homes[at] = (*home[:2], ("framework", *at[1])) if step.accesses or step.calls else None
                if homes[at]:
                    found[homes[at]] = tidy(step)
            if homes[at]:
                route.around.insert(0, (homes[at], project.node(home).lineno, home[0]))
        if (key := route.handler) and key[0] in outside:
            if len(key) < 3 or key[2][0] in outside:  # ListAPIView.as_view(queryset=...)
                route.handler, step = None, Step()
                inside(step, key, route.line, CALL, purpose(key))
                for to, (_, way) in step.calls.items():
                    (route.around if way in SURE else route.perhaps).append((to, route.line, route.path))
                continue
            route.handler = *key[2][:2], (*key[:2], key[2][2])
            if route.handler not in found:
                step = Step()
                inside(step, key, project.node(route.handler).lineno, CALL, purpose(key))
                found[route.handler] = tidy(step)
    return found


def _merged(steps: dict[Key, Step]) -> tuple[dict[Key, Step], dict[Key, Key]]:
    """One step for a function that does the same whatever it runs for;
    then for each step the one that stands for it."""
    versions = defaultdict(list)
    for key in steps:
        versions[key[:2]].append(key)
    if all(len(keys) == 1 for keys in versions.values()):
        return steps, {}
    # Alike until something tells them apart, and then those calling them.
    group = {key: (key[:2], 0) for key in steps}
    itself = {key: (tuple((a.how, a.table, a.by, frozenset(a.lines)) for a in step.accesses),
                    tuple(step.sql), tuple(step.unknown)) for key, step in steps.items()}
    while True:
        new, count = {}, 0
        for own, keys in versions.items():
            if len(keys) == 1:
                new[keys[0]], count = group[keys[0]], count + 1
                continue
            numbers: dict[tuple, int] = {}
            for key in keys:
                leads = frozenset((group[to], line, way, frozenset(steps[key].sites.get(to, {}).items()))
                                  for to, (line, way) in steps[key].calls.items())
                new[key] = own, numbers.setdefault((group[key], itself[key], leads), len(numbers))
            count += len(numbers)
        done = count == len(set(group.values()))
        group = new
        if done:
            break
    first: dict[tuple, Key] = {}
    for key in sorted(steps, key=len):
        first.setdefault(group[key], key)
    kept = {}
    for key, step in steps.items():
        if first[group[key]] != key:
            continue
        calls, sites = {}, {}
        for to, place in step.calls.items():
            old = calls.get(first[group[to]])
            if old is None or old[1] not in SURE and place[1] in SURE:  # as in _lead
                calls[first[group[to]]] = place
        for to, lines in step.sites.items():
            into = sites.setdefault(first[group[to]], {})
            for line, skips in lines.items():
                into[line] = into.get(line, skips) & skips
        kept[key] = replace(step, calls=calls, sites=sites)
    return kept, {key: first[group[key]] for key in steps}


def _table(name: str, tables: dict[str, Table]) -> dict:
    # SQL may write the schema in front: public.users
    table = tables.get(name) or tables.get(name.rpartition(".")[2]) or Table(name)
    return {"path": table.path, "line": table.line, "model": table.model, "derived": table.derived,
            "body": [list(part) for part in table.body]}


def _route(route: Route, number: dict[Key, int]) -> dict:
    return {"method": route.method, "url": route.url, "framework": route.framework,
            "kind": route.kind, "trigger": route.trigger,
            "path": route.path, "line": route.line,
            "handler": number.get(route.handler),
            "around": [{"to": number[key], "line": line, "path": path, "way": way}
                       for places, way in ((route.through, MIDDLEWARE), (route.before, GROUP),
                                           (route.around, FRAMEWORK if route.framework == "Django" else DEPENDS),
                                           (route.perhaps, REFERENCE))
                       for key, line, path in places],
            "unknown": [*route.unknown, *([] if route.handler else ["没有找到处理它的函数"])]}


def _sites(step: Step, to: Key, steps: dict[Key, Step]) -> dict:
    """Where a function is certainly called, if there is more to say of
    it than the one line."""
    other = steps[to]
    # Only lines that lead on.
    telling = {line for sites in other.sites.values() for line in sites} \
        | {line for access in other.accesses for line in access.lines}
    sites = [[line, sorted(skips & telling)] for line, skips in sorted(step.sites.get(to, {}).items())]
    return {"sites": sites} if len(sites) > 1 or any(skips for _, skips in sites) else {}


def _step(project: Project, texts: dict[str, str], key: Key, steps: dict[Key, Step],
          number: dict[Key, int]) -> dict:
    node, step = project.node(key), steps[key]
    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    # Only the head of a class: its methods are steps of their own.
    end = node.end_lineno
    if isinstance(node, ast.ClassDef):
        end = min([end, *(min([p.lineno, *(d.lineno for d in p.decorator_list)]) - 1
                          for p in node.body if isinstance(p, FUNCTIONS))])
    return {
        "name": project.qualname(key), "path": key[0], "line": start, "end": end,
        "code": "\n".join(texts[key[0]].split("\n")[start - 1:end]),
        "calls": [{"to": number[to], "line": line, "way": way} | _sites(step, to, steps) for to, (line, way) in
                  sorted(step.calls.items(), key=lambda item: item[1][0])],
        "tables": [{"line": a.line, "how": a.how, "table": a.table, "by": a.by}
                   | ({"lines": sorted(a.lines)} if len(a.lines) > 1 else {})
                   for a in step.accesses],
        "sql": [{"line": line, "text": text} for line, text in step.sql],
        "unknown": [{"line": line, "what": what, "common": common}
                    for line, what, common in dict.fromkeys(step.unknown)]}


# --- questions ------------------------------------------------------------------

class Reached(NamedTuple):
    """A step on the way: the one before it, whether each step of some
    way is certain, and the lines none of the certain ways can run."""

    before: int | None
    sure: bool
    skipped: frozenset[int] = frozenset()

    def runs(self, access: dict) -> bool:
        """Whether the use of a table in the step is certain."""
        return self.sure and not self.skipped.issuperset(access.get("lines", (access["line"],)))


def led_to(call: dict, without: frozenset[int]) -> frozenset[int] | None:
    """The lines a call of a step keeps from running, when the step does
    not run the lines ``without``; None if the call is not certain."""
    if call["way"] not in SURE:
        return None
    sites = [skips for line, skips in call.get("sites", [[call["line"], []]]) if line not in without]
    return frozenset.intersection(*map(frozenset, sites)) if sites else None


def spread(data: dict, starts: Iterable[int], perhaps: Iterable[int] = ()) -> dict[int, Reached]:
    """Every step that some steps may run, themselves included; also what
    those that ``perhaps`` run lead to."""
    found = {start: Reached(None, True) for start in starts}
    # First along certain calls only. A step is looked at again when
    # another way to it runs more of its lines.
    waiting = deque(found)
    while waiting:
        at = waiting.popleft()
        for call in data["steps"][at]["calls"]:
            if (skips := led_to(call, found[at].skipped)) is None:
                continue
            old = found.get(call["to"])
            if old is None:
                found[call["to"]] = Reached(at, True, skips)
            elif old.skipped <= skips:
                continue
            else:
                found[call["to"]] = old._replace(skipped=old.skipped & skips)
            waiting.append(call["to"])
    for start in perhaps:
        found.setdefault(start, Reached(None, False))
    waiting = deque(found)
    while waiting:
        at = waiting.popleft()
        for call in data["steps"][at]["calls"]:
            if call["to"] not in found:
                found[call["to"]] = Reached(at, False)
                waiting.append(call["to"])
    return found


def reach(data: dict, route: dict) -> dict[int, Reached]:
    """Every step an endpoint may run."""
    handler = [] if route["handler"] is None else [route["handler"]]
    return spread(data, [*handler, *(a["to"] for a in route["around"] if a["way"] in SURE)],
                  [a["to"] for a in route["around"] if a["way"] not in SURE])


def tables_of(data: dict, route: dict) -> dict[str, dict]:
    """Tables by name: how they are used, whether that is certain to be
    on the way, and the steps doing it."""
    found: dict[str, dict] = {}
    for at, way in reach(data, route).items():
        for access in data["steps"][at]["tables"]:
            entry = found.setdefault(access["table"], {"how": set(), "sure": False, "steps": []})
            entry["how"].add(access["how"])
            entry["sure"] |= way.runs(access)
            entry["steps"].append(at)
    return found


def _how(entry: dict) -> str:
    how = entry["how"] - {MENTION} or {MENTION}
    text = "、".join(OPERATIONS[h] for h in (READ, WRITE, SCHEMA, MENTION) if h in how)
    return text if entry["sure"] else text + "，不一定走到"


def noun(data: dict) -> str:
    """What the starting points of a project are together."""
    return KINDS[HTTP] if all(route["kind"] == HTTP for route in data["routes"]) else "起点"


def summary(data: dict) -> str:
    routes = data["routes"]
    kinds = Counter(route["kind"] for route in routes)
    with_tables = sum(1 for route in routes if tables_of(data, route))
    counts = "、".join(f"{kinds[kind]} 个{word}" for kind, word in KINDS.items() if kinds[kind])
    lines = [f"{counts or '0 个接口'}，其中 {with_tables} 个查到了数据表；"
             f"经过 {sum(s.get('kind') != ENDPOINT for s in data['steps'])} 个函数，涉及 {len(data['tables'])} 张表。"]
    if sent := data.get("requests"):
        if sent["matched"] or sent["unmatched"]:
            lines.append(f"页面发出的请求：{sent['matched']} 处对上了后端接口，{len(sent['unmatched'])} 处没有对上"
                         + ("：" if sent["unmatched"] else "。"))
            lines += [f"  {r['path']}:{r['line']}  {request_text(r)}（{r['why']}）" for r in sent["unmatched"][:20]]
            lines += [f"  …… 还有 {len(sent['unmatched']) - 20} 处"] if len(sent["unmatched"]) > 20 else []
        if unseen := sent["unseen"]:
            lines.append(f"页面用到的文件里，另有 {len(unseen)} 处写了接口地址，但没连到页面发出的请求上。"
                         "可能漏了请求，也可能只是图片地址或说明文字：")
            lines += [f"  {r['path']}:{r['line']}  {r['url']}" for r in unseen[:5]]
            lines += [f"  …… 还有 {len(unseen) - 5} 处，--json 里有全部"] if len(unseen) > 5 else []
    if missed := incomplete(data):
        lines.append(f"注意：{missed['text']}")
    if data["unread"]:
        lines.append(f"有 {len(data['unread'])} 个文件读不了：" + "、".join(data["unread"][:5])
                     + (" 等" if len(data["unread"]) > 5 else ""))
    if not routes:
        lines.append(KNOWN)
    if data.get("not_enabled"):
        from .impact import how_to_enable  # needs this module

        lines.append(how_to_enable(data["not_enabled"]))
    lines += ontology.summary(data.get("ontology"))
    return "\n".join(lines) + "\n"


def request_text(request: dict) -> str:
    return f"{request['method']} {request['url']}".replace(DYNAMIC, "〈运行时确定〉")


def look_up(data: dict, query: str) -> dict:
    """The endpoints, tables, business objects or functions a question names."""
    query = query.strip().replace("＜", "<").replace("＞", ">")  # as copied from a diagram
    if objects := ontology.named(data.get("ontology"), query, own=True):
        return _stored(objects)
    method, _, rest = query.partition(" ")
    url = rest.strip() if rest and method.isupper() else query
    asked = method if rest and method.isupper() else None

    def fits(route: dict) -> bool:
        return asked in (None, route["method"]) or route["method"] == ANY

    named = [r for r in data["routes"] if r["kind"] != HTTP
             and query in (r["url"], f"{r['method']} {r['url']}")]
    routes = [r for r in data["routes"] if r["url"] == url and fits(r) and r["kind"] in (HTTP, PAGE)] \
        or [r for r in named if query != r["url"] or "/" in url]
    if not routes and url.startswith("/"):
        web = [r for r in data["routes"] if r["kind"] in (HTTP, PAGE)]
        matched = [(literal, r) for r in web if fits(r)
                   and (literal := _matches(r["url"], url)) is not None]
        closest = max((literal for literal, _ in matched), default=0)
        routes = [r for literal, r in matched if literal == closest] \
            or [r for r in web if url.rstrip("/") in r["url"] and fits(r)]
    if routes:
        return {"kind": "routes", "routes": routes}
    names = {name for name, table in data["tables"].items()
             if query.lower() in (name.lower(), table["model"].lower(),
                                  name.lower().rpartition(".")[2])}
    if names:
        return {"kind": "table", "tables": sorted(names)}
    # "sendalerts" is enough for "manage.py sendalerts".
    if named := named or [r for r in data["routes"] if r["kind"] != HTTP
                          and r["url"].endswith(" " + query)]:
        return {"kind": "routes", "routes": named}
    path, _, name = query.rpartition(":")
    steps = [i for i, s in enumerate(data["steps"]) if name in (
        s["name"], s["name"].rpartition(".")[2]) and s["path"].endswith(path)]
    if steps:
        return {"kind": "steps", "steps": steps}
    if objects := ontology.named(data.get("ontology"), query):
        return _stored(objects)
    return {"kind": "none"}


def _stored(objects: list[dict]) -> dict:
    """The tables of business objects, or why there are none."""
    tables = sorted({o["table"] for o in objects if o["table"]})
    return {"kind": "table", "tables": tables} if tables else {"kind": "none", "objects": objects}


def _matches(pattern: str, url: str) -> int | None:
    """Whether a path with parameters takes a real one, /posts/3: how
    many of its characters are spelled out, or None."""
    parts = re.split(r"(<[^>]+>|\{[^}]+\})", pattern)
    fixed = [part for part in parts if part[:1] not in ("<", "{")]
    fits = re.fullmatch("".join(
        re.escape(part) if part[:1] not in ("<", "{") else ".*" if part == DYNAMIC else
        ".+" if "path:" in part or ":path" in part else "[^/]+" for part in parts), url)
    return sum(map(len, fixed)) if fits else None


def details(data: dict, answer: dict) -> dict:
    """An answer with all that belongs to it, for programs."""
    if answer["kind"] == "routes":
        routes = []
        for route in answer["routes"]:
            found = reach(data, route)
            routes.append(route | {
                "tables": {name: {"how": sorted(t["how"]), "sure": t["sure"]}
                           for name, t in sorted(tables_of(data, route).items())},
                "steps": {at: data["steps"][at] | {"sure": way.sure}
                          for at, way in found.items()}})
        return {"kind": "routes", "routes": routes}
    if answer["kind"] == "none":
        return answer
    results = []
    for one in answer.get("tables") or answer["steps"]:
        is_table = answer["kind"] == "table"
        users = []
        for route in data["routes"]:
            found = tables_of(data, route) if is_table else reach(data, route)
            if one in found:
                users.append({key: route[key] for key in ("method", "url", "kind", "path", "line")} | (
                    {"how": sorted(found[one]["how"]), "sure": found[one]["sure"]} if is_table
                    else {"sure": found[one].sure}))
        results.append(({"name": one} | data["tables"][one] if is_table else data["steps"][one])
                       | {"routes": users})
    return {"kind": answer["kind"], "found": results}


def render(data: dict, answer: dict, most: int = 20) -> str:
    out: list[str] = []
    if answer["kind"] == "routes":
        if len(answer["routes"]) > 5:
            out.append(f"有 {len(answer['routes'])} 个{noun(data)}符合：")
            out += [_line(data, route) for route in answer["routes"][:most]]
            if len(answer["routes"]) > most:
                out.append(f"  …… 还有 {len(answer['routes']) - most} 个")
        else:
            for route in answer["routes"]:
                out += [*_tree(data, route), ""]
    elif answer["kind"] in ("table", "steps"):
        wanted = answer.get("tables") or answer["steps"]
        for one in wanted:
            if answer["kind"] == "table":
                table = data["tables"][one]
                place = f"（模型 {table['model']}，{table['path']}:{table['line']}）" \
                    if table["path"] else ""
                out.append(f"表 {ontology.with_names(data.get('ontology'), one)}{place}")
                users = [(r, _how(t[one])) for r in data["routes"] if one in (t := tables_of(data, r))]
            else:
                step = data["steps"][one]
                out.append(f"{step['name']}（{step['path']}:{step['line']}）")
                users = [(r, "" if found[one].sure else "不一定走到")
                         for r in data["routes"] if one in (found := reach(data, r))]
            if answer["kind"] == "table":
                out += _requirements(data, table, "改过读写它的代码，或它的模型",
                                     "没改过这些代码，只是改过的函数会走到它")
            elif step.get("reqs"):
                out += ["写过这个函数的需求：", *(f"  {_named(data, key)}" for key in step["reqs"])]
            out.append(f"用到它的{noun(data)}：{len(users)} 个")
            out += [f"  {r['method']} {r['url']}" + (f"  [{how}]" if how else "") for r, how in users]
            out.append("")
    elif answer.get("objects"):
        out += [f"业务对象 {ontology.title(o)} 没有对上表：{o['problem']}。" for o in answer["objects"]]
    else:
        out.append("没有找到这个接口、任务、命令、表或函数。只收录从它们会走到的函数。需求编号用 reqkb impact 查。")
    return "\n".join(out).rstrip() + "\n"


def _named(data: dict, key: str) -> str:
    about = data["requirements"][key]
    return f"{about['name']}  {about['title']}"


def _requirements(data: dict, place: dict, changed: str, passed: str, most: int = 20) -> list[str]:
    """Those of a starting point or table, the ones that changed it first."""
    out = []
    for title, wanted in ((changed, True), (passed, False)):
        found = [r for r in place.get("requirements", ()) if r["changed"] == wanted]
        if found:
            out += [f"{title}：{len(found)} 条需求", *(
                f"  {_named(data, r['key'])}" + (f"（{'、'.join(r['via'][:4])}）"
                                                if not wanted and r.get("via") else "")
                + ("" if r["sure"] else "  [不一定走到]") for r in found[:most])]
            out += [f"  …… 还有 {len(found) - most} 条"] if len(found) > most else []
    return out


def _line(data: dict, route: dict) -> str:
    tables = tables_of(data, route)
    return f"  {route['method']} {route['url']}" + (
        f"  [{route['trigger']}]" if route["trigger"] else "") + (
        "  → " + "，".join(f"{name}（{_how(t)}）" for name, t in sorted(tables.items()))
        if tables else "")


def _tree(data: dict, route: dict) -> Iterator[str]:
    """The way from an endpoint down, without the functions that lead
    to no table: their number is told."""
    yield f"{route['method']} {route['url']}  （{route['framework']}，{route['path']}:{route['line']}）"
    if route["trigger"]:
        yield f"  {'运行时间' if route['kind'] == SCHEDULE else '来自'}：{route['trigger']}"
    for text in route["unknown"]:
        yield f"  ? {text}"
    leads = _leading(data)
    neither = "不碰数据表，也不发请求" if data.get("requests") else "不碰数据表"
    shown: set[int] = set()

    def walk(at: int, line: str, way: str, event: str, depth: int,
             without: frozenset[int] | None = frozenset()) -> Iterator[str]:
        step, pad = data["steps"][at], "  " * depth
        said = f"{event}时" if event and way == EVENT else f"{event}时{WAYS[way]}" if event else WAYS[way]
        note = f"  [{said}]" if said else "" if without is not None else f"  [{UNLIKELY}]"
        here = Reached(None, True, without or frozenset())
        yield f"{pad}→ {step['name']}  {step['path']}:{step['line']}{line}{note}" + (
            f"  [{'、'.join(data['requirements'][k]['name'] for k in step['reqs'][:4])}"
            f"{' 等' if len(step['reqs']) > 4 else ''}]" if step.get("reqs") else "")
        if at in shown:
            if step["calls"] or step["tables"]:
                yield f"{pad}    （上面已展开）"
            return
        shown.add(at)
        for sql in step["sql"]:
            yield f"{pad}    SQL 第 {sql['line']} 行：{' '.join(sql['text'].split())[:160]}"
        for access in step["tables"]:
            yield f"{pad}    {OPERATIONS[access['how']]}表 {access['table']}（第 {access['line']} 行）" + (
                "" if here.runs(access) else f"  [{UNLIKELY}]")
        for item in (item for item in step["unknown"] if not item["common"]):
            yield f"{pad}    ? 第 {item['line']} 行查不到去向：{item['what']}"
        for request in step.get("unmatched", ()):
            yield f"{pad}    ? 第 {request['line']} 行的请求没有对上接口：{request_text(request)}（{request['why']}）"
        rest = [call for call in step["calls"] if call["to"] not in leads]
        for call in step["calls"]:
            if call["to"] in leads:
                yield from walk(call["to"], f"（第 {call['line']} 行）" if call["way"] in (
                    REQUEST, RENDER) else f"（第 {call['line']} 行调用）", call["way"], call.get("event", ""), depth + 1,
                                led_to(call, here.skipped))
        if rest:
            yield f"{pad}    另外用到 {len(rest)} 个{neither}的函数"
        if common := sum(item["common"] for item in step["unknown"]):
            yield f"{pad}    另有 {common} 处查不到去向的调用，像是字典、列表等自带的方法"

    if route["handler"] is not None:
        yield from walk(route["handler"], "", CALL, "", 1)
    for item in route["around"]:
        yield from walk(item["to"], f"（{item['path']}:{item['line']} 声明）", item["way"], item.get("event", ""), 1)
    tables = tables_of(data, route)
    yield "  涉及的表：" + ("，".join(f"{ontology.with_names(data.get('ontology'), name)}（{_how(t)}）" for name, t in sorted(tables.items()))
                       or "没有查到")
    yield from ("  " + line for line in _requirements(
        data, route, f"改过这个{KINDS[route['kind']]}",
        f"没改过{KINDS[route['kind']]}本身，只改过它会走到的函数"))


def _leading(data: dict) -> set[int]:
    """Steps from which a table, an endpoint or something unknown is reached."""
    callers = defaultdict(list)
    for i, step in enumerate(data["steps"]):
        for call in step["calls"]:
            callers[call["to"]].append(i)
    found = {i for i, step in enumerate(data["steps"]) if step["tables"] or step.get("kind") == ENDPOINT
             or step.get("unmatched") or any(not item["common"] for item in step["unknown"])}
    waiting = list(found)
    for at in waiting:
        new = set(callers[at]) - found
        found |= new
        waiting += new
    return found


def render_html(data: dict) -> str:
    try:
        with open(_TEMPLATE, encoding="utf-8") as fh:
            template = fh.read()
    except OSError as exc:
        raise SnapshotError(f"读不了网页模板：{exc}") from exc
    # "<" could end the script element the data sits in.
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*DATA*/null", text, 1)
