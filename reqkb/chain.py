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
from collections.abc import Iterator
from dataclasses import dataclass, field

from .atoms import Snapshot, SnapshotError
from .entries import ASYNC, HTTP, KINDS, PREPARED, PREPARING, SCHEDULE, SENDING, Found, \
    find_entries, task_of
from .interfaces import DYNAMIC
from .routes import ANY, Route, find_routes
from .sqltables import HOLE, READ, SCHEMA, WRITE, looks_like_sql, tables_in
from .values import FRAMEWORK_MODELS, FUNCTIONS, Key, Project, Value, tail
from .words import is_test_path

_TEMPLATE = os.path.join(os.path.dirname(__file__), "chain.html")
MENTION = "mention"  # a model used without saying how, as in a condition
OPERATIONS = {WRITE: "写", READ: "读", SCHEMA: "改结构", MENTION: "提到"}
# How one function leads to another.
CALL, DEPENDS, DECORATOR, REFERENCE, OVERRIDE = "call", "depends", "decorator", "reference", "override"
GROUP = "group"  # of commands
WAYS = {CALL: "", DEPENDS: "依赖注入", DECORATOR: "装饰器", REFERENCE: "只是引用，不一定执行",
        OVERRIDE: "可能是这个子类的实现", ASYNC: "放到后台异步执行",
        PREPARED: "准备好了后台任务，不一定投递", GROUP: "命令组，先执行"}
_SURE = {CALL, DEPENDS, DECORATOR, ASYNC, GROUP}
_SQL_CALLS = {"execute", "executemany", "executescript", "execute_sql", "raw", "text", "fetch",
              "fetchrow", "fetchval", "fetch_all", "fetch_one", "fetch_val", "read_sql",
              "read_sql_query", "exec_driver_sql", "mogrify", "iterate", "query", "sql", "SQL"}
_ORM = {"sqlalchemy", "sqlmodel", "flask_sqlalchemy"}
_STATEMENTS = {"select": READ, "exists": READ, "insert": WRITE, "update": WRITE, "delete": WRITE}
_WRITING = {"create", "acreate", "bulk_create", "abulk_create", "get_or_create", "aget_or_create",
            "update_or_create", "aupdate_or_create", "bulk_update", "abulk_update", "update",
            "aupdate", "delete", "adelete", "insert"}
_JOINING = {"add", "aadd", "remove", "aremove", "set", "aset", "clear", "aclear"}
_SAVING = {"save", "asave", "delete", "adelete"}
_SESSION_WRITES = {"add", "add_all", "delete", "merge", "bulk_save_objects",
                   "bulk_insert_mappings", "bulk_update_mappings"}
_SESSION_READS = {"get", "query", "get_one", "refresh", "get_or_404", "first_or_404"}
_SESSION_RE = re.compile(r"(?:^|[._])(?:session|sess|db|conn|connection|s)(?:\(\))?$", re.I)
# Names Python's own types have methods of as well. A call of one of these
# on something unknown is kept, but counted rather than listed.
_COMMON = {name for kind in (dict, list, set, str, bytes, re.Match, io.TextIOWrapper)
           for name in dir(kind)}
_SHOWN_SQL = 1500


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


@dataclass
class Step:
    """A function, or the body of a class, and what it does itself."""

    calls: dict[Key, tuple[int, str]] = field(default_factory=dict)  # -> line, way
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
        parts = path.removesuffix(".py").split("/")
        app = parts[parts.index("models") - 1] if "models" in parts[1:] else parts[-2:][0]
        return f"{app}_{node.name.lower()}", True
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
        self.uses = 0  # of tables, however often the same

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
        self.written: set[ast.Call] = set()  # queries that are part of a write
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

    def _lead(self, step: Step, key: Key, line: int, way: str) -> None:
        old = step.calls.get(key)
        if old is None or old[1] not in _SURE and way in _SURE:
            step.calls[key] = line, way

    def _use(self, step: Step, line: int, how: str, table: str, by: str = "orm") -> None:
        self.uses += 1
        if (table, how) not in self.seen:
            self.seen[table, how] = access = Access(line, how, table, by)
            step.accesses.append(access)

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

    def _decorator(self, node: ast.expr, path: str, step: Step) -> None:
        for part in ast.walk(node):
            if isinstance(part, ast.Call) and tail(part.func) in ("Depends", "Security") and part.args:
                for value in self.project.eval(part.args[0], path):
                    for key in self._runs(value):
                        self._lead(step, key, part.lineno, DEPENDS)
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
            return [value.key]
        if project.is_class(value):
            return [key for name in ("__init__", "__post_init__")
                    if (key := project.method(value.key, name))]
        if value.kind == "instance" and value.path in project.files:
            return [key] if (key := project.method(value.key, "__call__")) else []
        return []

    def _call(self, node: ast.Call, path: str, step: Step) -> None:
        project = self.project
        name, line = tail(node.func), node.func.end_lineno
        for key, way in self.entries.posted.get(node, ()):
            self._lead(step, key, line, way)
        values = project.eval(node.func, path)
        for value in values:
            for key in self._runs(value):
                self._lead(step, key, line, CALL)
                for other in self._overrides(key):
                    self._lead(step, other, line, OVERRIDE)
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
        owner = key[0], self.project.files[key[0]].top[qualname.rpartition(".")[0]]
        return sorted({(path, methods[node.name]) for path, index in
                       self.project.subclasses.get(owner, ()) if node.name in
                       (methods := self.project.class_of((path, index)).methods)})

    def _orm(self, node: ast.Call, name: str, values: frozenset, path: str, step: Step) -> None:
        line = node.func.end_lineno
        given = [*node.args, *(k.value for k in node.keywords)]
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
                    self._use(step, line, _STATEMENTS[name], table)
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
        bases = self.project.eval(base, path)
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
                self._use(step, line, WRITE if name in _WRITING else READ, self.models[model].name)
                for part in given:  # .join(Other)
                    if name in ("join", "outerjoin", "select_from", "add_entity"):
                        for table in self.tables(part, path):
                            self._use(step, line, READ, table)
            elif value.kind in ("instance", "super") and name in _SAVING \
                    and not any(self.project.is_function(v) for v in values):
                key = self.model(value._replace(kind="instance"))
                if key and self._is_django(key):
                    self._use(step, line, WRITE, self.models[key].name)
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

    def _joining(self, node: ast.expr, path: str) -> set[str]:
        """Tables that only join two others, behind ``user.followers``
        or a ManyToManyField."""
        found = set()
        if not isinstance(node, ast.Attribute):
            return found
        for value in self.project.eval(node.value, path):
            if value.kind != "instance" or not (model := self.model(value)) \
                    or value.path not in self.project.files:
                continue
            if node.attr.endswith("_set"):
                found |= self._joined_from(value.key, node.attr[:-4])
            for owner in self.project.bases(value.key)[0]:
                for given, _ in self.project.class_of(owner).attributes.get(node.attr, ()):
                    if not isinstance(given, ast.Call):
                        continue
                    kind = tail(given.func)
                    named = next((k.value for k in given.keywords
                                  if k.arg in ("secondary", "through", "link_model")), None)
                    if named is not None:
                        found |= self.tables(named, owner[0])
                        # followers = relationship(secondary=followers): the
                        # name outside the class, not the one just made.
                        if isinstance(named, ast.Name):
                            found |= {table for v in self.project.member(owner[0], named.id)
                                      if (table := self.made_table(v))}
                    elif kind == "ManyToManyField":
                        found.add(f"{self.models[model].name}_{node.attr}")
        return found

    def _joined_from(self, key: Key, name: str) -> set[str]:
        """The same from the other end: ``check.channel_set``."""
        found = set()
        for other, table in self.models.items():
            if other[0] in self.project.files and table.model.lower() == name:
                for field, given in self.project.class_of(other).attributes.items():
                    if any(isinstance(call, ast.Call) and tail(call.func) == "ManyToManyField"
                           and call.args and key in self.project.model_named(
                               call.args[0], other[0], other) for call, _ in given):
                        found.add(f"{table.name}_{field}")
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
            for value in project.eval(node.value, path):
                if node.attr in SENDING | PREPARING and (
                        task := task_of(project, self.entries.tasks, value)):
                    self._lead(step, task, node.end_lineno, ASYNC if node.attr in SENDING
                               or self.submits else PREPARED)
                if value.kind != "instance" or value.path not in project.files:
                    continue
                key = project.method(value.key, node.attr)
                if key and project.is_property(key):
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
        for value in self.project.eval(node.value, path):
            if value.kind == "instance" and (key := self.model(value)) \
                    and not self._is_django(key):
                self._use(step, node.lineno, WRITE, self.models[key].name)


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
    return chains_of(texts, copies) | {
        "repo": snapshot.info["repo"], "commit": snapshot.info["commit"],
        "root": "" if snapshot.info["root"] == "." else snapshot.info["root"]}


def chains_of(texts: dict[str, str], copies: dict[str, str] | None = None) -> dict:
    project = Project(texts, copies)
    routes, unclear = find_routes(project, is_test_path)
    entries = find_entries(project, is_test_path)
    routes += entries.routes
    unclear = sorted({*unclear, *entries.unclear})
    reader = _Reader(project, entries)
    steps: dict[Key, Step] = {}
    waiting = deque()
    for route in routes:
        waiting += [route.handler] if route.handler else []
        waiting += [key for key, _, _ in (*route.before, *route.around)]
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
        waiting += step.calls
    number = {key: i for i, key in enumerate(steps)}
    tables: dict[str, Table] = {}
    for table in reader.models.values():
        if table.name not in tables or table.path and not tables[table.name].path:
            tables[table.name] = table
    used = {a.table for step in steps.values() for a in step.accesses}
    return {
        "routes": [_route(route, number) for route in routes],
        "steps": [_step(project, texts, key, step, number) for key, step in steps.items()],
        "tables": {name: _table(name, tables) for name in sorted(used)},
        "unclear": [list(place) for place in unclear],
        "unread": sorted(project.unread),
    }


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
                       for places, way in ((route.before, GROUP), (route.around, DEPENDS))
                       for key, line, path in places],
            "unknown": [*route.unknown, *([] if route.handler else ["没有找到处理它的函数"])]}


def _step(project: Project, texts: dict[str, str], key: Key, step: Step,
          number: dict[Key, int]) -> dict:
    node = project.node(key)
    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    # Only the head of a class: its methods are steps of their own.
    end = node.end_lineno
    if isinstance(node, ast.ClassDef):
        end = min([end, *(min([p.lineno, *(d.lineno for d in p.decorator_list)]) - 1
                          for p in node.body if isinstance(p, FUNCTIONS))])
    return {
        "name": project.qualname(key), "path": key[0], "line": start, "end": end,
        "code": "\n".join(texts[key[0]].split("\n")[start - 1:end]),
        "calls": [{"to": number[to], "line": line, "way": way} for to, (line, way) in
                  sorted(step.calls.items(), key=lambda item: item[1][0])],
        "tables": [{"line": a.line, "how": a.how, "table": a.table, "by": a.by}
                   for a in step.accesses],
        "sql": [{"line": line, "text": text} for line, text in step.sql],
        "unknown": [{"line": line, "what": what, "common": common}
                    for line, what, common in dict.fromkeys(step.unknown)]}


# --- questions ------------------------------------------------------------------

def certain(call: dict) -> bool:
    return call["way"] in _SURE


def reach(data: dict, route: dict) -> dict[int, tuple[int | None, bool]]:
    """Every step an endpoint may run: the step before it on the
    shortest way, and whether each step of some way is certain."""
    starts = [a["to"] for a in route["around"]]
    if route["handler"] is not None:
        starts.insert(0, route["handler"])
    found: dict[int, tuple[int | None, bool]] = {}
    # First along certain steps only, then along the others.
    for sure in (True, False):
        waiting = deque(starts if sure else found)
        for start in starts if sure else ():
            found.setdefault(start, (None, True))
        while waiting:
            at = waiting.popleft()
            for call in data["steps"][at]["calls"]:
                if call["to"] not in found and (not sure or certain(call)):
                    found[call["to"]] = at, sure
                    waiting.append(call["to"])
    return found


def tables_of(data: dict, route: dict) -> dict[str, dict]:
    """Tables by name: how they are used, whether that is certain to be
    on the way, and the steps doing it."""
    found: dict[str, dict] = {}
    for at, (_, sure) in reach(data, route).items():
        for access in data["steps"][at]["tables"]:
            entry = found.setdefault(access["table"], {"how": set(), "sure": False, "steps": []})
            entry["how"].add(access["how"])
            entry["sure"] |= sure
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
             f"经过 {len(data['steps'])} 个函数，涉及 {len(data['tables'])} 张表。"]
    if data["unclear"]:
        lines.append(f"有 {len(data['unclear'])} 处声明看不懂，没有收录："
                     + "、".join(f"{path}:{line}" for path, line in data["unclear"][:5])
                     + (" 等" if len(data["unclear"]) > 5 else ""))
    if data["unread"]:
        lines.append(f"有 {len(data['unread'])} 个 Python 文件读不了：" + "、".join(data["unread"][:5])
                     + (" 等" if len(data["unread"]) > 5 else ""))
    if not routes:
        lines.append("目前只认 Flask、FastAPI 和 Django 的接口，以及常见库的定时任务、后台任务、消息消费和命令。")
    return "\n".join(lines) + "\n"


def look_up(data: dict, query: str) -> dict:
    """The endpoints, tables or functions a question names."""
    query = query.strip()
    method, _, rest = query.partition(" ")
    url = rest.strip() if rest and method.isupper() else query
    asked = method if rest and method.isupper() else None

    def fits(route: dict) -> bool:
        return asked in (None, route["method"]) or route["method"] == ANY

    named = [r for r in data["routes"] if r["kind"] != HTTP
             and query in (r["url"], f"{r['method']} {r['url']}")]
    routes = [r for r in data["routes"] if r["url"] == url and fits(r) and r["kind"] == HTTP] \
        or [r for r in named if query != r["url"] or "/" in url]
    if not routes and url.startswith("/"):
        web = [r for r in data["routes"] if r["kind"] == HTTP]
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
    return {"kind": "none"}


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
                "steps": {at: data["steps"][at] | {"sure": sure}
                          for at, (_, sure) in found.items()}})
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
                    else {"sure": found[one][1]}))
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
                out.append(f"表 {one}{place}")
                users = [(r, _how(t[one])) for r in data["routes"] if one in (t := tables_of(data, r))]
            else:
                step = data["steps"][one]
                out.append(f"{step['name']}（{step['path']}:{step['line']}）")
                users = [(r, "" if found[one][1] else "不一定走到")
                         for r in data["routes"] if one in (found := reach(data, r))]
            if answer["kind"] == "table":
                out += _requirements(data, table, "改过读写它的代码，或它的模型",
                                     "没改过这些代码，只是改过的函数会走到它")
            elif step.get("reqs"):
                out += ["写过这个函数的需求：", *(f"  {_named(data, key)}" for key in step["reqs"])]
            out.append(f"用到它的{noun(data)}：{len(users)} 个")
            out += [f"  {r['method']} {r['url']}" + (f"  [{how}]" if how else "") for r, how in users]
            out.append("")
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
    shown: set[int] = set()

    def walk(at: int, line: str, way: str, depth: int) -> Iterator[str]:
        step, pad = data["steps"][at], "  " * depth
        note = f"  [{WAYS[way]}]" if WAYS[way] else ""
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
            yield f"{pad}    {OPERATIONS[access['how']]}表 {access['table']}（第 {access['line']} 行）"
        for item in (item for item in step["unknown"] if not item["common"]):
            yield f"{pad}    ? 第 {item['line']} 行查不到去向：{item['what']}"
        rest = [call for call in step["calls"] if call["to"] not in leads]
        for call in step["calls"]:
            if call["to"] in leads:
                yield from walk(call["to"], f"（第 {call['line']} 行调用）", call["way"], depth + 1)
        if rest:
            yield f"{pad}    另外用到 {len(rest)} 个不碰数据表的函数"
        if common := sum(item["common"] for item in step["unknown"]):
            yield f"{pad}    另有 {common} 处查不到去向的调用，像是字典、列表等自带的方法"

    if route["handler"] is not None:
        yield from walk(route["handler"], "", CALL, 1)
    for item in route["around"]:
        yield from walk(item["to"], f"（{item['path']}:{item['line']} 声明）", item["way"], 1)
    tables = tables_of(data, route)
    yield "  涉及的表：" + ("，".join(f"{name}（{_how(t)}）" for name, t in sorted(tables.items()))
                       or "没有查到")
    yield from ("  " + line for line in _requirements(
        data, route, f"改过这个{KINDS[route['kind']]}",
        f"没改过{KINDS[route['kind']]}本身，只改过它会走到的函数"))


def _leading(data: dict) -> set[int]:
    """Steps from which a table or something unknown is reached."""
    callers = defaultdict(list)
    for i, step in enumerate(data["steps"]):
        for call in step["calls"]:
            callers[call["to"]].append(i)
    found = {i for i, step in enumerate(data["steps"]) if step["tables"]
             or any(not item["common"] for item in step["unknown"])}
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
