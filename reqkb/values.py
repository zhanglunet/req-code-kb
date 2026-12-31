"""What expressions in a Python project stand for, across its files.

Follows imports, annotations, assignments and return values, so that
``repo.save()`` leads to the ``save`` of the class ``repo`` is declared
as. Nothing is imported or run. What cannot be told gives no value at
all; several values mean that it may be any of them.
"""

from __future__ import annotations

import ast
import re
import warnings
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from functools import cached_property
from itertools import islice
from typing import NamedTuple

from .frameworks import known
from .names import Names
from .parse import _INVALID_SOURCE_ERRORS, _TOO_COMPLEX_ERRORS, _Visitor
from .sqltables import HOLE
from .templates import Pages, as_module, tail
from .testlinks import Module, _Resolver

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_MAX_DEPTH = 24
_MAX_TEXTS = 8  # versions kept of a text put together in branches
_MAX_STEPS = 5000  # expressions gone through for one text
_EXCEPT_RE = re.compile(r"^(\s*except\*?\s+)([\w.]+(?:\s*,\s*[\w.]+)+)\s*:", re.M)
# (path, index among its definitions); a method running for a more
# precise object than one of its own class has that Self as a third part.
Key = tuple[str, int]
# What ``self`` is: the path and index of its class, and where it was made,
# as (path, index of the call, the Self there); () where that tells nothing.
Self = tuple
_MAX_MADE = 3  # objects made with objects made with objects ...
# Annotations that stand for what is in them, and those holding many.
_AROUND = {"Optional", "Annotated", "Mapped", "Final", "ClassVar", "Awaitable", "Type", "type",
           "Union", "ForeignKey", "OneToOneField"}
_MANY = {"list", "List", "Sequence", "Iterable", "Collection", "set", "Set", "tuple", "Tuple",
         "QuerySet", "WriteOnlyMapped", "DynamicMapped", "Manager", "RelatedManager"}
_YIELDING = {"Generator", "Iterator", "AsyncGenerator", "AsyncIterator"}
# What takes one row out of a query, by the last part of its name.
_ONE = {"first", "last", "get", "one", "one_or_none", "scalar", "scalar_one", "scalar_one_or_none",
        "earliest", "latest", "create", "afirst", "alast", "aget", "acreate", "get_or_404",
        "first_or_404", "one_or_404", "get_object_or_404", "aget_object_or_404", "merge", "pop",
        "model_validate", "from_orm", "parse_obj", "construct", "refresh"}
_RELATIONS = {"ForeignKey", "OneToOneField"}
_MANY_RELATIONS = {"ManyToManyField", "relationship", "Relationship"}
# Models that come with a framework, by where they are imported from.
FRAMEWORK_MODELS = {"django.contrib.auth.models.User": "auth_user",
                    "django.contrib.auth.models.Group": "auth_group",
                    "django.contrib.contenttypes.models.ContentType": "django_content_type",
                    "django.contrib.auth.models.Permission": "auth_permission",
                    "django.contrib.sessions.models.Session": "django_session",
                    "rest_framework.authtoken.models.Token": "authtoken_token"}
# What a relation to the users of a project may name.
USER_RELATIONS = {"groups": "Group", "user_permissions": "Permission"}
_USERS = {"django.conf.settings.AUTH_USER_MODEL", "settings.AUTH_USER_MODEL"}


class Relation(NamedTuple):
    """A ForeignKey, OneToOneField or ManyToManyField of Django."""

    model: Key
    field: str
    kind: str
    to: Key
    call: ast.Call
    path: str  # of the call


class Value(NamedTuple):
    """One thing an expression may stand for.

    ``module``: the file ``path``. ``def``: a function or class of the
    project. ``instance``: of a class of the project. ``rows``: a query
    or collection of these. ``ext``: something of another package, by
    dotted ``name``, with ``()`` after each call; ``path`` and ``index``
    are then the place of the call that made it. ``super``: the bases
    of a class.

    ``made`` tells objects of one class apart that were given different
    classes, ``Repository(session, User)``: where an instance was made,
    and for a method the Self it runs for.
    """

    kind: str
    path: str = ""
    index: int = -1
    name: str = ""
    made: tuple = ()

    @property
    def key(self) -> Key:
        return self.path, self.index

    @property
    def runs(self) -> Key:
        """The key of a function, with what it runs for."""
        return (self.path, self.index, self.made) if self.made else self.key

    @property
    def last(self) -> str:
        """The last part of ``name``, without the brackets of a call."""
        return self.name.removesuffix("()").rpartition(".")[2]

    @property
    def package(self) -> str:
        return self.name.partition(".")[0].removesuffix("()")


def _parse(text: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # the indexed code's, not ours
        try:
            return ast.parse(text)
        except SyntaxError:
            # Python 3.14 takes "except A, B:"; older ones ask for brackets.
            newer = _EXCEPT_RE.sub(r"\1(\2):", text)
            if newer == text:
                raise
            return ast.parse(newer)


class Answer(frozenset):
    """Values, always gone through in the same order: where names refer
    to each other in a circle, the order decides what is found."""

    def __iter__(self) -> Iterator[Value]:
        return iter(sorted(frozenset.__iter__(self)))


def _told_apart(values: Iterable[Value]) -> Iterator[Value]:
    """The values without those that differ from another one only in the
    calls along the way: where ``query = query.filter(...)`` is written
    ten times, any of them may have run, in any order."""
    shortest: dict[tuple, Value] = {}
    for value in values:
        if value.kind != "ext" or value.name.count("()") < 2:
            yield value
            continue
        start = value.name.partition("()")[0]
        same = value.path, value.index, start, value.last, value.name.endswith("()")
        known = shortest.get(same)
        if known is None or (len(value.name), value.name) < (len(known.name), known.name):
            shortest[same] = value
    yield from shortest.values()


class SourceFile:
    """One Python file, with what its names and definitions are."""

    def __init__(self, path: str, text: str, tree: ast.Module | None = None) -> None:
        tree = tree or _parse(text)
        visitor = _Visitor()
        visitor.visit(tree)
        self.path, self.text, self.tree, self.names = path, text, tree, Names(tree)
        self.definitions = visitor.definitions
        self.index = {node: i for i, (_, node, _) in enumerate(self.definitions)}
        self.top = {}
        for i, (qualname, _, _) in enumerate(self.definitions):
            self.top.setdefault(qualname, i)
        # First parameter of a method -> its class, and whether it is an instance.
        self.selves: dict[ast.arg, tuple[int, bool]] = {}
        self.supers: dict[ast.Call, int] = {}
        self.loops: dict[ast.Name, ast.expr] = {}  # loop variable -> what it runs over
        self.added: dict[ast.Name, ast.expr] = {}  # target of += -> what is added
        self.withs: dict[ast.Name, ast.expr] = {}
        self.parts: dict[ast.Name, tuple[ast.expr, int]] = {}  # a, b = value -> value, place
        self.returned: dict[ast.AST, list[ast.expr]] = defaultdict(list)
        self.calls: list[ast.Call] = []
        self.call_index: dict[ast.Call, int] = {}
        self.functions: dict[ast.arg, ast.AST] = {}
        for qualname, node, in_class in self.definitions:
            if isinstance(node, FUNCTIONS) and in_class:
                owner = self.top[qualname.rpartition(".")[0]]
                kinds = [d.id for d in node.decorator_list if isinstance(d, ast.Name)]
                first = [*node.args.posonlyargs, *node.args.args][:1]
                if first and "staticmethod" not in kinds:
                    self.selves[first[0]] = owner, "classmethod" not in kinds
                for part in ast.walk(node):
                    if isinstance(part, ast.Call) and isinstance(part.func, ast.Name) \
                            and part.func.id == "super":
                        self.supers[part] = owner
        self._note(tree)
        self.called = {call.func for call in self.calls}

    def _note(self, tree: ast.AST) -> None:
        work: list[tuple[ast.AST, ast.AST | None]] = [(tree, None)]
        while work:
            node, function = work.pop()
            if isinstance(node, (*FUNCTIONS, ast.Lambda)):
                function = node
                arguments = node.args
                for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
                    self.functions[arg] = node
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                if isinstance(node.target, ast.Name):
                    self.loops[node.target] = node.iter
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                self.added[node.target] = node.value
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Tuple):
                for i, target in enumerate(node.targets[0].elts):
                    if isinstance(target, ast.Starred):
                        break
                    if isinstance(target, ast.Name):
                        self.parts[target] = node.value, i
            elif isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name):
                self.withs[node.optional_vars] = node.context_expr
            elif isinstance(node, ast.Return) and node.value is not None:
                self.returned[function].append(node.value)
            elif isinstance(node, ast.Call):
                self.call_index[node] = len(self.calls)
                self.calls.append(node)
            work += [(child, function) for child in ast.iter_child_nodes(node)]


class _Class(NamedTuple):
    """The names of a class: (value, annotation) as written in its body
    and on ``self``, and its methods."""

    attributes: dict[str, list[tuple[ast.expr | None, ast.expr | None]]]
    methods: dict[str, int]


class Project:
    """All readable Python files of one commit."""

    def __init__(self, texts: dict[str, str], duplicates: dict[str, str] | None = None,
                 templates: dict[str, str] | None = None) -> None:
        self.files: dict[str, SourceFile] = {}
        self.unread: list[str] = []
        # Files standing for a framework: read like the project's, never shown.
        self.outside, self.settings = known(texts)
        for path, text in (texts | self.outside).items():
            try:
                self.files[path] = SourceFile(path, text)
            except (*_INVALID_SOURCE_ERRORS, *_TOO_COMPLEX_ERRORS):
                self.unread.append(path)
        self.duplicates = duplicates or {}
        self._places = _Resolver({path: Module() for path in self.files}, self.duplicates)
        templates = templates if templates and self.settings else {}
        for path, text in templates.items():
            try:
                self.files[path] = SourceFile(path, text, as_module(path, text))
            except (*_INVALID_SOURCE_ERRORS, *_TOO_COMPLEX_ERRORS):
                self.unread.append(path)
        self.pages = Pages(self, templates.keys() & self.files.keys())
        self._classes: dict[Key, _Class] = {}
        self._bases: dict[Key, tuple[list[Key], list[str]]] = {}
        self._known: dict[tuple, frozenset[Value]] = {}
        self._passing: dict[tuple, frozenset[Value]] = {}
        self._active: set[tuple] = set()
        self._reading: set[ast.expr] = set()
        self._steps = 0  # taken for the text being read
        self._cut = 0  # how often a question was left unanswered to end a loop
        self.me: Self = ()  # what ``self`` is in the function being read
        self._keeping: dict[Key, bool] = {}
        self._changing: dict[tuple[Key, Key], bool] = {}
        self.relations: list[Relation] = []
        self._behind: dict[Key, dict[str, Value]] = {}
        # A ManyToManyField by the name it has at its other end.
        self.joined: dict[tuple[Key, str], Relation] = {}
        if self.settings:
            self._relate()

    # --- definitions ---------------------------------------------------

    def node(self, key: Key) -> ast.AST:
        return self.files[key[0]].definitions[key[1]][1]

    def qualname(self, key: Key) -> str:
        return self.files[key[0]].definitions[key[1]][0]

    def is_class(self, value: Value) -> bool:
        return value.kind == "def" and isinstance(self.node(value.key), ast.ClassDef)

    def is_function(self, value: Value) -> bool:
        return value.kind == "def" and isinstance(self.node(value.key), FUNCTIONS)

    def class_of(self, key: Key) -> _Class:
        if key not in self._classes:
            file = self.files[key[0]]
            qualname, node, _ = file.definitions[key[1]]
            attributes = defaultdict(list)
            methods = {}
            for part in _statements(node.body):
                if isinstance(part, (*FUNCTIONS, ast.ClassDef)):
                    methods[part.name] = file.index[part]
                elif isinstance(part, ast.Assign):
                    for target in part.targets:
                        if isinstance(target, ast.Name):
                            attributes[target.id].append((part.value, None))
                elif isinstance(part, ast.AnnAssign) and isinstance(part.target, ast.Name):
                    attributes[part.target.id].append((part.value, part.annotation))
            for index in methods.values():
                method = file.definitions[index][1]
                if not isinstance(method, FUNCTIONS):
                    continue
                for part in ast.walk(method):
                    targets = part.targets if isinstance(part, ast.Assign) else \
                        [part.target] if isinstance(part, ast.AnnAssign) else []
                    for target in targets:
                        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) \
                                and any(file.selves.get(b, (None,))[0] == key[1]
                                        for b in file.names.bindings(target.value)
                                        if isinstance(b, ast.arg)):
                            attributes[target.attr].append(
                                (part.value, getattr(part, "annotation", None)))
            self._classes[key] = _Class(dict(attributes), methods)
        return self._classes[key]

    def bases(self, key: Key) -> tuple[list[Key], list[str]]:
        """All classes a class inherits from, itself included, in the
        order Python looks in them; then the names of those from other
        packages."""
        key = key[:2]
        if key not in self._bases:
            with self.running_for(()):
                found = self._find_bases(key)
            if not self._active:  # else some names may not be known yet
                self._bases[key] = found
            return found
        return self._bases[key]

    def _find_bases(self, key: Key) -> tuple[list[Key], list[str]]:
        found, outside, waiting = [], [], [key]
        above: dict[Key, list[Key]] = defaultdict(list)
        for current in waiting:
            if current in found or current[0] not in self.files:
                continue
            found.append(current)
            for base in self.node(current).bases:
                for value in sorted(self.eval(base, current[0])):
                    if self.is_class(value):
                        waiting.append(value.key)
                        above[current].append(value.key)
                    elif value.kind == "ext":
                        outside.append(value.name)
        return found and (_in_order(key, above) or found), outside

    def method(self, key: Key, name: str) -> Key | None:
        for owner in self.bases(key)[0]:
            if name in (methods := self.class_of(owner).methods):
                return owner[0], methods[name]
        return None

    @cached_property
    def subclasses(self) -> dict[Key, set[Key]]:
        """Classes of the project by each class they inherit from."""
        found = defaultdict(set)
        for path, file in self.files.items():
            for index, (_, node, _) in enumerate(file.definitions):
                if isinstance(node, ast.ClassDef):
                    for base in self.bases((path, index))[0][1:]:
                        found[base].add((path, index))
        return found

    @cached_property
    def callable_names(self) -> set[str]:
        return {node.name for path, file in self.files.items() if path not in self.outside
                for _, node, _ in file.definitions}

    def is_property(self, key: Key) -> bool:
        return any(ast.unparse(d).endswith("property")
                   for d in getattr(self.node(key), "decorator_list", ()))

    @staticmethod
    def function(path: str, index: int) -> Value:
        return Value("def", path, index)

    @staticmethod
    def instance(path: str, index: int, made: tuple = ()) -> Value:
        return Value("instance", path, index, made=made)

    def given(self, value: Value, name: str) -> list[tuple[ast.expr, str]]:
        """What the nearest class says a name is, or ``as_view(name=...)``,
        with the file it says so in."""
        if value.made and (given := self._setting(value.made, name)):
            return [(given, value.made[0])]
        for owner in self.bases(value.key)[0]:
            if pairs := self.class_of(owner).attributes.get(name):
                return [(part, owner[0]) for part, _ in pairs
                        if part is not None and not (isinstance(part, ast.Constant) and part.value is None)]
        return []

    # --- what self is ---------------------------------------------------

    @contextmanager
    def running_for(self, me: Self) -> Iterator[None]:
        before, self.me = self.me, me
        try:
            yield
        finally:
            self.me = before

    def bind(self, value: Value, method: Key) -> Key:
        """A method as it runs for a value, ``self`` of a class or an
        instance: with its Self where that can change what it does."""
        if value.kind == "super":
            me = self.me or (method[0] in self.outside or self._changes(value.key, method[:2])) \
                and (*value.key, ())
            return (*method[:2], me) if me else method
        if value.kind != "instance" or value.path not in self.files:
            return method
        if value.made or method[0] in self.outside or self._changes(value.key, method[:2]):
            return *method[:2], (*value.key, value.made)
        return method

    def _changes(self, key: Key, method: Key) -> bool:
        """Whether a class has names of its own that the methods it
        inherits, together with this one, use of ``self``."""
        qualname = self.qualname(method)
        owner = method[0], self.files[method[0]].top.get(qualname.rpartition(".")[0], -1)
        if owner == key or owner[1] < 0:
            return False
        if qualname.rpartition(".")[2] in ("save", "delete") and any(
                base.startswith("django.db.models") for base in self.bases(key)[1]):
            return True  # of an abstract model: which table it writes is told by the class
        if (key, owner) not in self._changing:
            above = self.bases(owner)[0]
            names: set[str] = set()
            for path, index in above:
                file = self.files[path]
                for at in self.class_of((path, index)).methods.values():
                    for part in ast.walk(file.definitions[at][1]):
                        if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name) \
                                and any(file.selves.get(b, (None,))[0] == index
                                        for b in file.names.bindings(part.value)
                                        if isinstance(b, ast.arg)):
                            names.add(part.attr)
            own = [self.class_of(k) for k in self.bases(key)[0] if k not in above]
            line = self.bases(key)[0]
            self._changing[key, owner] = line[line.index(owner) + 1:] != above[1:] and any(
                at in self.files[path].supers.values() for path, at in above) or any(
                names & (class_.methods.keys() | class_.attributes.keys()) for class_ in own)
        return self._changing[key, owner]

    def _keeps(self, key: Key) -> bool:
        """Whether objects of a class may differ by a class they were
        given: ``self.model = model``, or an object that has one."""
        if key not in self._keeping:
            self._keeping[key] = False  # for circles
            self._keeping[key] = any(self._keeps_given(owner) for owner in self.bases(key)[0])
        return self._keeping[key]

    def _keeps_given(self, owner: Key) -> bool:
        file, class_ = self.files[owner[0]], self.class_of(owner)
        for pairs in class_.attributes.values():
            for given, _ in pairs:
                if not isinstance(given, ast.Name):
                    continue
                for arg in file.names.bindings(given):
                    if not isinstance(arg, ast.arg) or arg not in file.functions \
                            or getattr(file.functions[arg], "name", "") != "__init__":
                        continue
                    if arg.annotation is None or any(
                            tail(part) in ("type", "Type") for part in ast.walk(arg.annotation)
                            if isinstance(part, ast.expr)):
                        return True
                    with self.running_for(()):
                        values = self.annotated(arg.annotation, owner[0])
                    if any(v.kind == "instance" and v.path in self.files and self._keeps(v.key)
                           for v in values):
                        return True
        return False

    def _maker(self, node: ast.Call, file: SourceFile, key: Key) -> tuple:
        """Where an object is made, if it is given a class to keep."""
        if not self._keeps(key):
            return ()
        depth, outer = 0, self.me
        while outer and outer[2]:
            depth, outer = depth + 1, outer[2][2]
        if depth >= _MAX_MADE:
            return ()
        given = [*node.args, *(k.value for k in node.keywords)]
        if any(self.is_class(v) or v.kind == "instance" and v.made
               for part in given for v in self.eval(part, file.path)):
            return file.path, file.call_index[node], self.me
        return ()

    def _given(self, arg: ast.arg, file: SourceFile) -> frozenset[Value]:
        """What a parameter of ``__init__`` was given for this Self."""
        function = file.functions.get(arg)
        if not self.me or not self.me[2] or getattr(function, "name", "") != "__init__":
            return Answer()
        path, index, outer = self.me[2]
        call, where = self.files[path].calls[index], path
        if tail(call.func) in ("as_view", "action"):
            return Answer()
        for owner in self.bases(self.me[:2])[0]:
            at = self.class_of(owner).methods.get("__init__")
            if at is None:
                continue
            init = self.node((owner[0], at))
            if init is function:
                part = _argument(call, init, arg)
                with self.running_for(outer):
                    return self.eval(part, where)
            # super().__init__(session, model): the names here stand for
            # what this __init__ was given in turn.
            above = next((c for c in ast.walk(init) if isinstance(c, ast.Call)
                          and isinstance(c.func, ast.Attribute) and c.func.attr == "__init__"
                          and c.func.value in self.files[owner[0]].supers), None)
            if above is None:
                return Answer()
            call, where, outer = above, owner[0], self.me
        return Answer()

    def _precise(self, found: Iterable[Value]) -> set[Value]:
        """Without the instances that another one tells more of."""
        found = set(found)
        above = {key for v in found if v.kind == "instance" and v.made
                 for key in self.bases(v.key)[0]}
        return {v for v in found if v.kind != "instance" or v.made or v.key not in above}

    def _relate(self) -> None:
        """Finds the relations between the models of Django, and what
        each is called from the other end."""
        for path, file in self.files.items():
            for index, (_, node, _) in enumerate(file.definitions):
                if not isinstance(node, ast.ClassDef) or path in self.outside:
                    continue
                for owner in self.bases((path, index))[0]:
                    for name, given in self.class_of(owner).attributes.items():
                        call = given[-1][0]
                        kind = tail(call.func) if isinstance(call, ast.Call) else ""
                        if kind in _RELATIONS or kind == "ManyToManyField":
                            self.relations += [Relation((path, index), name, kind, key, call, owner[0])
                                               for part in [*call.args[:1], *_keyword(call, "to")][:1]
                                               for key in self.model_named(part, owner[0], (path, index))]
        behind: dict[Key, dict[str, Value]] = defaultdict(dict)
        for one in self.relations:
            plain = self.qualname(one.model).rpartition(".")[2].lower()
            named = next((texts[0] for part in _keyword(one.call, "related_name")
                          if (texts := self.texts(part, one.path)) and len(texts) == 1), None)
            name = (named or plain + ("" if one.kind == "OneToOneField" else "_set")).replace("%(class)s", plain)
            if one.kind == "ManyToManyField":
                self.joined.setdefault((one.to, name), one)
            behind[one.to].setdefault(name, Value("instance" if one.kind == "OneToOneField" else "rows", *one.model))
        # What was found out before did not know of these.
        self._bases.clear()
        self._known.clear()
        self._behind = dict(behind)

    # --- names across files --------------------------------------------

    def _file(self, path: str) -> SourceFile | None:
        return self.files.get(self.duplicates.get(path, path))

    def lookup(self, dotted: str, path: str) -> frozenset[Value]:
        """What an imported name, as Names writes it, stands for."""
        with self.running_for(()):
            return self._answer(("lookup", dotted, path), lambda: self._lookup(dotted, path))

    def _lookup(self, dotted: str, path: str) -> Iterable[Value]:
        level = len(dotted) - len(dotted.lstrip("."))
        parts = [part for part in dotted[level:].split(".") if part]
        for size in range(len(parts), -1 if level else 0, -1):
            places = self._places._modules(parts[:size], level, path)
            if not places:
                continue
            values = {Value("module", place) for place in places}
            for part in parts[size:]:
                values = {v for value in values for v in self.attribute(value, part)}
            return values
        if dotted == "flask_login.current_user" and self._logged_in:
            return self._logged_in
        return () if level else (Value("ext", name=dotted),)

    @cached_property
    def _logged_in(self) -> set[Value]:
        """The user of Flask-Login: what ``@login.user_loader`` returns."""
        return {value for path, file in self.files.items()
                for i, (_, node, _) in enumerate(file.definitions)
                if any(tail(d) == "user_loader" for d in node.decorator_list)
                for value in self.result((path, i)) if value.kind == "instance"}

    def member(self, path: str, name: str) -> frozenset[Value]:
        """What a name of a module stands for."""
        with self.running_for(()):
            return self._answer(("member", path, name), lambda: self._member(path, name))

    def _member(self, path: str, name: str) -> Iterable[Value]:
        file = self._file(path)
        if file is None:
            return ()
        bindings = file.names.module_bindings()
        if name in bindings:
            return self._bound(bindings[name], file)
        place = path.removesuffix("/__init__.py") + "/" + name
        if path.endswith("__init__.py") and place in self._places.places:
            return (Value("module", self._places.places[place]),)
        for star in bindings.get("*", ()):
            found = {v for value in self.lookup(star.removesuffix("*").rstrip(".")
                                                if star.strip(".*") else star[:-1], path)
                     if value.kind == "module" and value.path != path
                     for v in self.member(value.path, name)}
            if found:
                return found
        if path in self.outside:  # only a part of the framework is there
            package = path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
            return (Value("ext", name=f"{package}.{name}"),)
        return ()

    def _bound(self, bindings: Iterable, file: SourceFile) -> set[Value]:
        found: set[Value] = set()
        for binding in bindings:
            if isinstance(binding, str):
                found |= self.lookup(binding, file.path)
            elif binding in file.index:
                found.add(Value("def", file.path, file.index[binding]))
            elif isinstance(binding, ast.arg):
                found |= self._parameter(binding, file)
            elif binding in file.loops:
                found |= {Value("instance", *v.key) for v in
                          self.eval(file.loops[binding], file.path) if v.kind == "rows"}
            elif binding in file.withs:
                # with session_scope() as session: what it yields
                found |= {Value("instance", *v.key) if v.kind == "rows" else v
                          for v in self.eval(file.withs[binding], file.path)}
            elif binding in file.parts:
                found |= self._part(*file.parts[binding], file.path)
            elif isinstance(binding, ast.expr) and not (
                    isinstance(binding, ast.Name) and not isinstance(binding.ctx, ast.Load)):
                found |= self.eval(binding, file.path)
        return found

    def _part(self, node: ast.expr, at: int, path: str) -> set[Value]:
        """One of several values taken at once: ``user, made = ...``."""
        if isinstance(node, ast.Await):
            node = node.value
        if isinstance(node, ast.Tuple):
            return set(self.eval(node.elts[at], path)) if at < len(node.elts) else set()
        if not isinstance(node, ast.Call):
            return set()
        if tail(node.func).endswith(("get_or_create", "update_or_create")):  # of Django
            return {Value("instance", *v.key) for v in self.eval(node, path)
                    if v.kind in ("rows", "instance") and at == 0}
        found = set()
        for value in self.eval(node.func, path):
            declared = getattr(self.node(value.key), "returns", None) \
                if self.is_function(value) else None
            if isinstance(declared, ast.Subscript) and tail(declared.value) in ("tuple", "Tuple") \
                    and isinstance(declared.slice, ast.Tuple) and at < len(declared.slice.elts):
                found |= self.annotated(declared.slice.elts[at], value.path)
        return found

    def _parameter(self, arg: ast.arg, file: SourceFile) -> set[Value]:
        if arg in file.selves:
            owner, is_instance = file.selves[arg]
            if self.me and is_instance and (file.path, owner) in self.bases(self.me[:2])[0]:
                return {Value("instance", *self.me[:2], made=self.me[2])}
            return {Value("instance" if is_instance else "def", file.path, owner)}
        if given := self._handed(arg, file) or self._given(arg, file):
            return set(given)
        if arg.annotation is not None and (found := self.annotated(arg.annotation, file.path)):
            return set(found)
        for injected in self.injected(arg, file):
            if injected is not None and (found := {
                    v for value in self.eval(injected, file.path)
                    for v in self.called(value)}):
                return found
        return set()

    def _handed(self, arg: ast.arg, file: SourceFile) -> frozenset[Value]:
        """What a framework gives a method: ``perform_create(self, serializer)``."""
        function = file.functions.get(arg)
        if not self.outside or function not in file.index or not file.definitions[file.index[function]][2]:
            return frozenset()
        plain = [*function.args.posonlyargs, *function.args.args]
        owner = file.path, file.top[file.definitions[file.index[function]][0].rpartition(".")[0]]
        if self.me and owner in self.bases(self.me[:2])[0]:
            value = Value("instance", *self.me[:2], made=self.me[2])
        else:
            value = Value("instance", *owner)
        for path, index in self.bases(value.key)[0]:
            at = self.class_of((path, index)).methods.get(function.name)
            if path not in self.outside or at is None or arg not in plain:
                continue
            there = self.node((path, at)).args.args
            named = there[plain.index(arg)].annotation if plain.index(arg) < len(there) else None
            if named is None:
                return frozenset()
            return frozenset(v for giving in self.attribute(value, named.id) for v in self.called(giving))
        return frozenset()

    def injected(self, arg: ast.arg, file: SourceFile) -> Iterator[ast.expr | None]:
        """What ``Depends`` gives a parameter, by default or in its
        annotation; None for ``Depends()``, which is its own type."""
        function = file.functions.get(arg)
        if function is None:
            return
        given = function.args
        plain = [*given.posonlyargs, *given.args]
        defaults = dict(zip(reversed(plain), reversed(given.defaults)))
        defaults |= {a: d for a, d in zip(given.kwonlyargs, given.kw_defaults) if d}
        waiting = [(defaults.get(arg), file.path), (arg.annotation, file.path)]
        for part, path in waiting:
            if isinstance(part, ast.Call):
                name = ast.unparse(part.func).rpartition(".")[2]
                if name in ("Depends", "Security"):
                    yield next(iter(part.args), next(
                        (k.value for k in part.keywords if k.arg == "dependency"), None))
            elif isinstance(part, ast.Subscript) and tail(part.value) == "Annotated" \
                    and isinstance(part.slice, ast.Tuple):
                waiting += [(item, path) for item in part.slice.elts[1:]]

    def asked(self, node: ast.expr, path: str) -> list[Key]:
        """What ``user_passes_test(check)`` asks before a view runs."""
        node, path = self.alias(node, path)
        if not isinstance(node, ast.Call) or tail(node.func) != "user_passes_test":
            return []
        given = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "test_func"), None)
        return [v.runs for v in self.eval(given, path) if self.is_function(v)]

    def alias(self, node: ast.expr, path: str) -> tuple[ast.expr, str]:
        """The expression a name stands for, wherever it was assigned,
        and the file it is in; the node itself if it is not a name."""
        for _ in range(_MAX_DEPTH):
            file = self._file(path)
            if isinstance(node, ast.Name):
                bindings = file.names.bindings(node) \
                    or file.names.module_bindings().get(node.id, [])
            elif isinstance(node, ast.Attribute):
                modules = [v for v in self.eval(node.value, path) if v.kind == "module"]
                if len(modules) != 1:
                    return node, path
                path = modules[0].path
                bindings = self._file(path).names.module_bindings().get(node.attr, [])
            else:
                return node, path
            if len(bindings) != 1:
                return node, path
            binding = bindings[0]
            while isinstance(binding, str):
                name = binding.rpartition(".")[2]
                module = binding.removesuffix(name)
                if module.strip("."):
                    module = module[:-1]
                modules = [v for v in self.lookup(module, path) if v.kind == "module"] \
                    if module else []
                if len(modules) != 1:
                    return node, path
                path = modules[0].path
                found = self._file(path).names.module_bindings().get(name, [])
                if len(found) != 1:
                    return node, path
                binding = found[0]
            if not isinstance(binding, ast.expr) or binding is node or (
                    isinstance(binding, ast.Name) and not isinstance(binding.ctx, ast.Load)):
                return node, path
            node = binding
        return node, path

    def annotated(self, node: ast.expr, path: str) -> frozenset[Value]:
        """What a value with this annotation is."""
        with self.running_for(()):
            return self._answer(("annotated", node, path), lambda: self._annotated(node, path))

    def _annotated(self, node: ast.expr, path: str) -> Iterable[Value]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                return self.annotated(ast.parse(node.value, mode="eval").body, path)
            except _INVALID_SOURCE_ERRORS:
                return ()
        if isinstance(node, ast.BinOp):  # X | None
            return self.annotated(node.left, path) | self.annotated(node.right, path)
        if isinstance(node, ast.Subscript):
            name = tail(node.value)
            inner = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            if name in _AROUND:
                if name == "Annotated":
                    inner = inner[:1]
                return {v for part in inner for v in self.annotated(part, path)}
            if name in _YIELDING and all(isinstance(part, (ast.Name, ast.Attribute)) for part in inner[:1]):
                # -> Generator[Session]: of what is yielded, the first
                return {v if v.kind == "ext" else Value("rows", *v.key)
                        for v in self.annotated(inner[0], path)}
            if name in _MANY:
                return {Value("rows", *v.key) for part in inner
                        for v in self.annotated(part, path) if v.kind in ("instance", "rows")}
            return self.annotated(node.value, path)
        if not isinstance(node, (ast.Name, ast.Attribute)):
            return ()
        found = set()
        for value in self._scoped(node, path):
            if self.is_class(value):
                found.add(Value("instance", *value.key))
            elif value.kind == "ext" and value.name in FRAMEWORK_MODELS:
                found.add(Value("instance", value.name))
            elif value.kind == "ext" and "()" not in value.name and value.name:
                found.add(value._replace(name=value.name + "()"))
        if not found:
            target, where = self.alias(node, path)
            if target is not node:
                return self.annotated(target, where)
        return found

    def _scoped(self, node: ast.expr, path: str) -> frozenset[Value]:
        """``eval`` for annotations, whose names may have no scope."""
        file = self._file(path)
        if isinstance(node, ast.Name) and not file.names.bindings(node):
            found = self.member(path, node.id)
            if not found and node.id in file.top:
                return frozenset({Value("def", file.path, file.top[node.id])})
            return found
        if isinstance(node, ast.Attribute):
            return frozenset(v for base in self._scoped(node.value, path)
                             for v in self.attribute(base, node.attr))
        return self.eval(node, path)

    # --- expressions ---------------------------------------------------

    def _answer(self, question: tuple, work) -> frozenset[Value]:
        question = *question, self.me
        if (known := self._known.get(question)) is not None:
            return known
        if question in self._passing:
            self._cut += 1
            return self._passing[question]
        if question in self._active or len(self._active) > _MAX_DEPTH * 8:
            self._cut += 1
            return Answer()
        self._active.add(question)
        cut = self._cut
        try:
            found = Answer(_told_apart(work()))
        finally:
            self._active.discard(question)
        # An answer cut short only holds for the question it was part of.
        if cut == self._cut or not self._active:
            self._known[question] = found
        else:
            self._passing[question] = found
        if not self._active:
            self._passing.clear()
        return found

    def eval(self, node: ast.expr | None, path: str) -> frozenset[Value]:
        if node is None:
            return frozenset()
        return self._answer(("eval", node, path), lambda: self._eval(node, path))

    def _eval(self, node: ast.expr, path: str) -> Iterable[Value]:
        file = self._file(path)
        if isinstance(node, ast.Name):
            if bindings := file.names.bindings(node):
                return self._bound(bindings, file)
            return () if file.names.builtin(node) is None else self.member(path, node.id)
        if isinstance(node, ast.Attribute):
            found = {v for value in self.eval(node.value, path)
                     for v in self.attribute(value, node.attr)}
            if tail(node.value) == "request" and all(
                    v.kind == "ext" and v.package in ("django", "rest_framework") for v in found):
                return self.of_request(node.attr, path) or found
            if path in self.pages and node not in file.called:  # without brackets
                return {v for value in found for v in (
                    (value,) if not self.is_function(value) else
                    self.called(value) if self.pages.calls(value) else ())}
            return found
        if isinstance(node, ast.Call):
            return self._call(node, file)
        if isinstance(node, (ast.Await, ast.NamedExpr, ast.Starred)):
            return self.eval(node.value, path)
        if isinstance(node, ast.IfExp):
            return self.eval(node.body, path) | self.eval(node.orelse, path)
        if isinstance(node, ast.BoolOp):
            return {v for part in node.values for v in self.eval(part, path)}
        if isinstance(node, ast.Subscript):
            values = self.eval(node.value, path)
            one = not isinstance(node.slice, ast.Slice)
            return {Value("instance", *v.key) if v.kind == "rows" and one else v for v in values
                    if v.kind in ("rows", "def")}
        if isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp)):
            return {Value("rows", *v.key) for v in self.eval(node.elt, path)
                    if v.kind == "instance"}
        if isinstance(node, (ast.List, ast.Tuple)):
            return {Value("rows", *v.key) for part in node.elts for v in self.eval(part, path)
                    if v.kind == "instance"}
        return ()

    def attribute(self, value: Value, name: str) -> frozenset[Value]:
        return self._answer(("attribute", value, name), lambda: self._attribute(value, name))

    def _attribute(self, value: Value, name: str) -> Iterable[Value]:
        if value.kind == "module":
            return self.member(value.path, name)
        if value.kind == "ext":
            if value.name in FRAMEWORK_MODELS and name == "objects":
                return (Value("rows", value.name),)
            return (value._replace(name=f"{value.name}.{name}"),)
        if value.kind == "rows":
            # The query goes on, with the methods of its manager.
            return (Value("rows", value.path, value.index, name),)
        if value.path not in self.files:  # a model of the framework
            return (Value("rows", value.path, value.index),) if name == "objects" else self._other_end(value, name)
        if value.kind == "def" and not self.is_class(value):
            return ()
        if value.kind == "instance" and value.made and (given := self._setting(value.made, name)):
            with self.running_for(()):
                return self.eval(given, value.made[0])
        if value.path in self.pages and value.kind == "instance" and not self.method(value.key, name):
            return self.pages.context(value, name)
        owners, outside = self.bases(value.key)
        if value.kind == "super":  # the next one of the class it runs for
            line = self.bases(self.me[:2])[0] if self.me else owners
            owners = line[line.index(value.key) + 1:] if value.key in line else owners[1:]
        for owner in owners:
            found = self._own(owner, name, value)
            if found:
                return found
        if value.kind == "super":
            return (Value("super", value.path, value.index, name),)
        if value.kind == "def" and name in ("objects", "query"):
            return (Value("rows", *value.key),)
        if value.kind == "instance" and (behind := self._other_end(value, name)):
            return behind
        # The other side of a Django relation: project.check_set
        if value.kind == "instance" and name.endswith("_set"):
            return {Value("rows", path, i) for path, file in self.files.items()
                    for i, (_, node, _) in enumerate(file.definitions)
                    if isinstance(node, ast.ClassDef) and node.name.lower() == name[:-4]}
        return {Value("ext", name=f"{base}().{name}" if value.kind == "instance"
                      else f"{base}.{name}") for base in outside
                if base.partition(".")[0] in ("flask", "fastapi")}

    def _setting(self, made: tuple, name: str) -> ast.expr | None:
        """What a view was given in place of a name of its class:
        ``Posts.as_view(queryset=...)``, ``@action(serializer_class=...)``."""
        call = self.files[made[0]].calls[made[1]]
        if tail(call.func) not in ("as_view", "action"):
            return None
        return next((k.value for k in call.keywords if k.arg == name), None)

    def _other_end(self, value: Value, name: str) -> tuple[Value, ...]:
        """What a relation of another model to this one is called here,
        ``project.checks``; and what every user of Django has."""
        for key in self.bases(value.key)[0] or [value.key]:
            if found := self._behind.get(key, {}).get(name):
                return (found,)
        if name in USER_RELATIONS and any(value.key == user.key for user in self.user):
            return (Value("rows", f"django.contrib.auth.models.{USER_RELATIONS[name]}"),)
        return ()

    def of_request(self, name: str, path: str) -> frozenset[Value]:
        """What Django, or a middleware of the project, puts on a request."""
        if self.settings is None:
            return frozenset()
        if name == "user":
            # An API finds the user by itself, except for what asks Django first.
            by_itself = "rest_framework/views.py" in self.outside and (
                path not in self.outside or path.startswith("rest_framework/")
                and path != "rest_framework/authentication.py")
            return self.user if self.settings.signs_in or by_itself else frozenset()
        return frozenset(v for value, where in self._put_on_requests.get(name, ()) for v in self.eval(value, where)
                         if v.kind == "instance" and v.path in self.files)

    @cached_property
    def user(self) -> frozenset[Value]:
        """The user a request of Django has."""
        found = self.lookup("django.contrib.auth._User", "") if self.settings else ()
        return frozenset(Value("instance", *v.key) if self.is_class(v) else Value("instance", v.name)
                         for v in found if self.is_class(v) or v.kind == "ext" and v.name in FRAMEWORK_MODELS)

    @cached_property
    def _put_on_requests(self) -> dict[str, list[tuple[ast.expr, str]]]:
        """``request.profile = ...`` in the middleware of a project."""
        found = defaultdict(list)
        paths = {v.path for name, (path, _) in self.settings.middleware.items() for v in self.lookup(name, path)
                 if v.kind == "def"}
        for path in sorted(paths - self.outside.keys()):
            for part in ast.walk(self.files[path].tree):
                for target in part.targets if isinstance(part, ast.Assign) else ():
                    if isinstance(target, ast.Attribute) and tail(target.value) == "request":
                        found[target.attr].append((part.value, path))
        return found

    def _own(self, owner: Key, name: str, value: Value) -> set[Value]:
        """A name as one class defines it."""
        path, class_ = owner[0], self.class_of(owner)
        if name in class_.methods:
            key = path, class_.methods[name]
            key = self.bind(value, key)
            if value.kind != "def" and self.is_property(key):
                return set(self.result(key))
            return {Value("def", *key[:2], made=key[2] if len(key) > 2 else ())}
        if value.made or path in self.outside:  # self.model = model, in __init__
            with self.running_for((*value.key, value.made)):
                return self._attributes_of(owner, name, value)
        return self._attributes_of(owner, name, value)

    def _attributes_of(self, owner: Key, name: str, value: Value) -> set[Value]:
        path, class_ = owner[0], self.class_of(owner)
        found: set[Value] = set()
        for given, annotation in class_.attributes.get(name, ()):
            if annotation is not None:
                found |= self.annotated(annotation, path)
            if given is None:
                continue
            relation = tail(given.func) if isinstance(given, ast.Call) else ""
            if relation in _RELATIONS | _MANY_RELATIONS:
                many = relation in _MANY_RELATIONS
                for argument in given.args[:1] or [k.value for k in given.keywords if k.arg == "to"]:
                    found |= {Value("rows" if many else "instance", *key)
                              for key in self.model_named(argument, path, owner)}
            else:
                found |= self.eval(given, path)
        if name in ("objects", "query") and name in class_.attributes:
            found.add(Value("rows", *value.key))
        return self._precise(found)

    def model_named(self, node: ast.expr, path: str, owner: Key) -> list[Key]:
        """The class a relation names, as itself or as text."""
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            values = self.eval(node, path)
            if any(v.kind == "ext" and v.name in _USERS for v in values):
                return [v.key for v in self.user]
            return [(v.name, -1) if v.kind == "ext" else v.key for v in values
                    if self.is_class(v) or v.kind == "ext" and v.name in FRAMEWORK_MODELS]
        if node.value == "auth.User":
            return [v.key for v in self.user]
        name = node.value.rpartition(".")[2]
        if name == "self":
            return [owner]
        found = [(p, f.top[name]) for p, f in self.files.items()
                 if name in f.top and isinstance(f.definitions[f.top[name]][1], ast.ClassDef)]
        near = [key for key in found if key[0] == path]
        return near or (found if len(found) == 1 else [])

    def _call(self, node: ast.Call, file: SourceFile) -> Iterable[Value]:
        if node in file.supers:
            return (Value("super", file.path, file.supers[node]),)
        if file.path in self.pages and (gives := self.pages.called(node, file.path)) is not None:
            return gives
        found: set[Value] = set()
        name = tail(node.func)
        # .options(joinedload(Post.tag)): still rows of the same model
        given = [v for part in node.args for v in self.eval(part, file.path)] if name != "options" else []
        rows = {Value("instance" if name in _ONE else "rows", *v.key) for v in given
                if v.kind == "rows" or self.is_class(v) or (
                    v.kind == "ext" and v.name in FRAMEWORK_MODELS)}
        functions = self.eval(node.func, file.path)
        for value in functions:
            if value.kind == "ext":
                found.add(Value("ext", file.path, file.call_index[node], value.name + "()"))
                if value.name in FRAMEWORK_MODELS:
                    found.add(Value("instance", value.name))
            elif value.kind == "rows":
                found.add(Value("instance" if name in _ONE else "rows", *value.key))
            elif self.is_class(value):
                found.add(Value("instance", *value.key, made=self._maker(node, file, value.key)))
            else:
                found |= self.called(value)
        # session.get(User, id), select(User), session.scalars(query)
        if rows and all(v.kind in ("ext", "rows") for v in functions):
            found |= rows
        elif not functions and isinstance(node.func, ast.Attribute):
            # User.model_validate(...): a class method of another package
            found |= {Value("instance" if name in _ONE else "rows", *v.key)
                      for v in self.eval(node.func.value, file.path) if self.is_class(v)}
        return found

    def called(self, value: Value) -> frozenset[Value]:
        """What calling something gives."""
        if value.kind == "ext":
            return frozenset({value._replace(name=value.name + "()")})
        if self.is_class(value):
            return frozenset({Value("instance", *value.key)})
        if value.kind == "instance" and value.path in self.files:
            if key := self.method(value.key, "__call__"):
                return self.result(key)
        return self.result(value.runs) if value.kind == "def" else frozenset()

    def result(self, key: Key) -> frozenset[Value]:
        """What a function returns."""
        with self.running_for(key[2] if len(key) > 2 else ()):
            return self._answer(("result", key), lambda: self._result(key))

    def _result(self, key: Key) -> Iterable[Value]:
        file, node = self.files[key[0]], self.node(key)
        if not isinstance(node, FUNCTIONS):
            return ()
        if node.returns is not None and tail(node.returns) != "Any" \
                and (found := self.annotated(node.returns, key[0])):
            # -> Repository, but which one: return Repository(session, User)
            if any(v.kind == "instance" and v.path in self.files and self._keeps(v.key) for v in found):
                kept = {v.key for v in found if v.kind == "instance"}
                return self._precise({*found, *(
                    v for v in self.returns(key) if v.kind == "instance" and v.made
                    and kept & set(self.bases(v.key)[0]))})
            return found
        return self.returns(key)

    def returns(self, key: Key) -> frozenset[Value]:
        """The same by its ``return`` alone, whatever is declared."""
        with self.running_for(key[2] if len(key) > 2 else ()):
            return self._answer(("returns", key), lambda: {
                v for part in self.files[key[0]].returned[self.node(key)]
                for v in self.eval(part, key[0])})

    # --- text ----------------------------------------------------------

    def texts(self, node: ast.expr | None, path: str, depth: int = 0) -> list[str] | None:
        """The text an expression may be, with ``HOLE`` for each part
        only known at run time; None if it need not be text."""
        # A name put together from itself: query = query.strip()
        if node is None or depth > _MAX_DEPTH or node in self._reading:
            return None
        if not self._reading:
            self._steps = 0
        self._steps += 1
        if self._steps > _MAX_STEPS:
            return None
        self._reading.add(node)
        try:
            return self._texts(node, path, depth + 1)
        finally:
            self._reading.discard(node)

    def _texts(self, node: ast.expr, path: str, depth: int) -> list[str] | None:
        if isinstance(node, ast.Constant):
            return [node.value] if isinstance(node.value, str) else None
        if isinstance(node, ast.JoinedStr):
            parts = [[value.value] if isinstance(value, ast.Constant) else
                     self.texts(value.value, path, depth) or [HOLE] for value in node.values]
            return _joined(parts)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
            left = self.texts(node.left, path, depth)
            if isinstance(node.op, ast.Mod):
                return left and [re.sub(r"%(?:\(\w+\))?[sdr]", HOLE, text) for text in left]
            right = self.texts(node.right, path, depth)
            return _joined([left or [HOLE], right or [HOLE]]) if left or right else None
        if isinstance(node, ast.IfExp):
            both = [self.texts(part, path, depth) for part in (node.body, node.orelse)]
            return [text for part in both for text in part or ()][:_MAX_TEXTS] or None
        if isinstance(node, ast.Call):
            name = tail(node.func)
            if isinstance(node.func, ast.Attribute):
                base = self.texts(node.func.value, path, depth)
                if base and name == "format":
                    return [re.sub(r"\{[^{}]*\}", HOLE, text) for text in base]
                if base and name in ("removeprefix", "removesuffix") and node.args:
                    cut = self.texts(node.args[0], path, depth)
                    return [getattr(text, name)(cut[0]) for text in base] \
                        if cut and len(cut) == 1 and HOLE not in cut[0] else None
                if base and name in ("strip", "lower", "upper", "lstrip", "rstrip"):
                    return base
                if name == "escape" and node.args and any(
                        v.kind == "ext" and v.name == "re.escape" for v in self.eval(node.func, path)):
                    return self.texts(node.args[0], path, depth)
            if name in ("text", "dedent", "SQL", "cleandoc", "str") and node.args:
                return self.texts(node.args[0], path, depth)
            return None
        file = self._file(path)
        if isinstance(node, ast.Name):
            bindings = file.names.bindings(node)
            if depth > _MAX_DEPTH - 8:
                # Soon too deep: take what the text starts with first.
                bindings = sorted(bindings, key=lambda b: isinstance(b, ast.expr) and any(
                    isinstance(part, ast.Name) and part.id == node.id for part in ast.walk(b)))
            # No more is read than is kept: each part added in
            # sql = sql + "..." leads to all the others again.
            found = list(islice(
                (text for b in bindings if isinstance(b, ast.expr) and b not in file.added
                 and not (isinstance(b, ast.Name) and not isinstance(b.ctx, ast.Load))
                 for text in self.texts(b, path, depth) or ()), _MAX_TEXTS))
            if found and (more := [self.texts(file.added[b], path, depth) or [HOLE]
                                   for b in bindings if isinstance(b, ast.AST) and b in file.added]):
                rest = "".join(part[0] for part in more)
                found = [text + rest for text in found]
            if found:
                return found
        if isinstance(node, (ast.Name, ast.Attribute)):
            target, where = self.alias(node, path)
            if target is not node:
                return self.texts(target, where, depth)
            if isinstance(node, ast.Attribute):
                for value in self.eval(node.value, path):
                    if value.kind in ("def", "instance") and value.path in self.files \
                            and (value.kind == "instance" or self.is_class(value)):
                        for owner in self.bases(value.key)[0]:
                            given = self.class_of(owner).attributes.get(node.attr, ())
                            if len(given) == 1 and given[0][0] is not None:
                                return self.texts(given[0][0], owner[0], depth)
        return None


def _in_order(key: Key, above: dict[Key, list[Key]], inside: tuple = ()) -> list[Key]:
    """The order Python looks in a class and those above it; [] if it
    has none, as for bases that are not certain."""
    if key in inside:
        return []
    lines = [_in_order(base, above, (*inside, key)) for base in above.get(key, ())]
    if not all(lines):
        return []
    found, lines = [key], [*lines, [*above.get(key, ())]]
    while lines := [line for line in lines if line]:
        first = next((line[0] for line in lines if not any(line[0] in other[1:] for other in lines)), None)
        if first is None:
            return []
        found.append(first)
        lines = [line[1:] if line[0] == first else line for line in lines]
    return found


def _joined(parts: list[list[str]]) -> list[str]:
    found = [""]
    for part in parts:
        found = [text + more for text in found for more in part][:_MAX_TEXTS]
    return found


def _keyword(call: ast.Call, name: str) -> list[ast.expr]:
    return [k.value for k in call.keywords if k.arg == name]


def _argument(call: ast.Call, function: ast.AST, arg: ast.arg) -> ast.expr | None:
    """What a call gives a parameter of a method, ``self`` left out."""
    given = next((k.value for k in call.keywords if k.arg == arg.arg), None)
    plain = [*function.args.posonlyargs, *function.args.args][1:]
    if given is None and arg in plain and not any(
            isinstance(a, ast.Starred) for a in call.args[:plain.index(arg) + 1]):
        given = next(iter(call.args[plain.index(arg):]), None)
    if given is None and arg in plain:
        defaults = dict(zip(reversed(plain), reversed(function.args.defaults)))
        given = defaults.get(arg)
    return given


def _statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Statements of a class, those under ``if`` and ``try`` included."""
    for part in body:
        yield part
        if isinstance(part, (ast.If, ast.Try, ast.With)):
            yield from _statements(part.body)
            yield from _statements(getattr(part, "orelse", []))
