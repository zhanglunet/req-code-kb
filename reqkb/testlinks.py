"""Which definitions and commands Python code uses (docs/atom-index.md).

Links follow names and imports, not spelling: ``CliRunner()`` in a test
counts for the class its import leads to, not for any class so named.
Using something is not proof of checking it, and what a test reaches
only through fixtures, strings or subprocesses is not seen. A test also
counts what helpers in its file use; other code only what it uses itself.
In a test, ``call`` and ``helper`` say that the target runs, as far as
the code shows; all else is a ``reference``.

``collect`` reads one file while its syntax tree is at hand and keeps
references as text; ``link_tests`` then follows them across files.

A reference is a dotted name: ``pkg.mod.Class.method`` or a relative
``.mod.name`` as imported, or ``:Class.method`` for the file itself.
``()`` marks an instance, as in ``pkg.Runner().invoke``.
"""

from __future__ import annotations

import ast
import re
import shlex
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import chain

from .names import Names

_MAX_DEPTH = 12  # steps through aliases, re-exports or base classes
_MAX_STEPS = 2000  # tried for one reference before giving it up
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_RESUMING = {"__next__", "__anext__", "send", "asend"}
_WRAPPING = {"enumerate", "filter", "iter", "map", "zip"}  # iterate only when iterated
# Functions looking at a coroutine or generator without running it: builtin, imported.
_INSPECTING = {"bool", "callable", "hasattr", "id", "isinstance", "print", "repr", "str", "type"}
_TELLING = {"isasyncgen", "isawaitable", "iscoroutine", "isgenerator"}
Key = tuple[str, int]  # (path, index of the atom in its file)


@dataclass
class Use:
    line: int
    via: str  # call or reference; decorator or base in other code
    targets: list[str]
    arguments: list[str | None] | None = None  # command line given along
    called: str | None = None  # name as written, if this is a call
    consumed: bool = False  # whether a coroutine or generator so made would run
    dormant: bool = False  # in a lambda or generator expression not seen to run
    helper: str | None = None  # "run" or only "passed" on, if in a helper of a test


@dataclass
class Command:
    function: int  # indexes of the atoms in the file
    interface: int
    name: str
    parameters: list[dict]
    parent_node: ast.expr | None  # replaced by ``parent`` in ``collect``
    parent: list[str] = field(default_factory=list)


@dataclass
class Module:
    """What other files need to know about one Python file."""

    definitions: dict[str, list[int]] = field(default_factory=dict)
    classes: dict[int, list[str]] = field(default_factory=dict)  # -> bases
    exports: dict[str, list[str]] = field(default_factory=dict)
    properties: set[int] = field(default_factory=set)
    lazy: set[int] = field(default_factory=set)  # calling these only makes an object
    stars: list[str] = field(default_factory=list)  # ``pkg.mod.``, ready for a name
    uses: dict[int, list[Use]] = field(default_factory=dict)  # by test
    others: dict[int, list[Use]] = field(default_factory=dict)  # by any other atom
    commands: list[Command] = field(default_factory=list)
    # (group, command, its name there or None for its own)
    attached: list[tuple[list[str], list[str], str | None]] = field(default_factory=list)


@dataclass(frozen=True)
class Link:
    target: Key
    line: int
    via: str
    candidates: int  # how many definitions the reference may mean


class _Reader:
    def __init__(self, definitions: list, names: Names) -> None:
        self.names = names
        self.nodes: dict[str, list[ast.AST]] = {}
        for qualname, node, _ in definitions:
            self.nodes.setdefault(qualname, []).append(node)
        # First parameter of a method -> its class or an instance of it.
        self.selves: dict[ast.arg, str] = {}
        for qualname, node, in_class in definitions:
            if in_class and isinstance(node, _FUNCTIONS):
                parameters = [*node.args.posonlyargs, *node.args.args]
                kinds = [names.builtin(d) for d in node.decorator_list]
                if parameters and "staticmethod" not in kinds:
                    owner = f":{qualname.rpartition('.')[0]}"
                    self.selves[parameters[0]] = owner if "classmethod" in kinds else f"{owner}()"
        self.qualnames = {node: qualname for qualname, node, _ in definitions}
        # Many tests share a helper.
        self._used: dict[ast.AST, tuple] = {}

    @cached_property
    def consumed(self) -> set[ast.AST]:
        """Expressions, or what the names there stand for, that are
        awaited, iterated, entered or given to a function."""
        found: set[ast.AST] = set()
        for node in chain(self.names.running, self.names.expressions):
            if isinstance(node, (ast.Await, ast.YieldFrom, ast.Starred)):
                found.add(node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                found.add(node.iter)
            elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp)):
                found |= {part.iter for part in node.generators}
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                found |= {item.context_expr for item in node.items}
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], (ast.Tuple, ast.List)):
                found.add(node.value)
            elif isinstance(node, ast.Compare):
                found |= {value for op, value in zip(node.ops, node.comparators)
                          if isinstance(op, (ast.In, ast.NotIn))}
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and node.func.attr in _RESUMING:
                    found.add(node.func.value)
                if not self._inspects(node.func) and not self._wraps(node):
                    found |= {*node.args, *(k.value for k in node.keywords)}
        waiting = list(found)
        while waiting:
            node = waiting.pop()
            within: list = []
            if isinstance(node, ast.Name):
                within = [v for v in self.names.bindings(node) if isinstance(v, ast.AST)]
            elif isinstance(node, ast.GeneratorExp):
                within = [part.iter for part in node.generators]
            elif self._wraps(node):
                within = node.args
            waiting += (new := set(within) - found)
            found |= new
        return found

    def is_lazy(self, node: ast.AST) -> bool:
        """Whether calling a function only makes a coroutine or generator."""
        return isinstance(node, ast.AsyncFunctionDef) or node in self.names.generators

    def _wraps(self, node: ast.AST) -> bool:
        return isinstance(node, ast.Call) and self.names.builtin(node.func) in _WRAPPING

    def _inspects(self, function: ast.expr) -> bool:
        if isinstance(function, ast.Attribute):
            return function.attr in _TELLING
        if self.names.builtin(function) in _INSPECTING:
            return True
        return isinstance(function, ast.Name) and function.id in _TELLING \
            and not any(isinstance(v, ast.AST) for v in self.names.bindings(function))

    @cached_property
    def dormant(self) -> set[ast.AST]:
        """What stands in lambdas that are not called here and in
        generator expressions that are not consumed."""
        waiting = [node for node in self.names.running
                   if isinstance(node, (ast.Lambda, ast.GeneratorExp))]
        found: set[ast.AST] = set()
        if not waiting:
            return found
        called = {value for node in self.names.expressions if isinstance(node, ast.Call)
                  for value in (node.func, *self.names.bindings(node.func))}
        for node in waiting:
            parts: list[ast.AST] = []
            if isinstance(node, ast.Lambda) and node not in called:
                parts = [node.body]
            elif isinstance(node, ast.GeneratorExp) and node not in self.consumed:
                # Only the first iterable is evaluated at once.
                parts = [node.elt, *node.generators[0].ifs, *node.generators[1:]]
            for part in parts:
                found.update(ast.walk(part))
        return found

    def targets(self, node: ast.AST, depth: int = 0) -> list[str]:
        """References for everything an expression may be; [] if unsure."""
        if depth > _MAX_DEPTH:
            return []
        if isinstance(node, ast.Attribute):
            return [f"{base}.{node.attr}" for base in self.targets(node.value, depth + 1)]
        if isinstance(node, ast.Call):
            return [f"{base}()" for base in self.targets(node.func, depth + 1)]
        if not isinstance(node, ast.Name):
            return []
        return self.bound(self.names.bindings(node), depth) \
            or self.names.star_targets(node)

    def bound(self, values: list, depth: int = 0) -> list[str]:
        found: list[str] = []
        for value in values:
            if isinstance(value, str):
                targets = [value]
            elif value in self.qualnames:
                targets = [f":{self.qualnames[value]}"]
            elif value in self.selves:
                targets = [self.selves[value]]
            elif isinstance(value, ast.Name) and not isinstance(value.ctx, ast.Load):
                return []  # a loop variable and the like
            else:
                targets = self.targets(value, depth + 1)
            if not targets:
                return []
            found += targets
        return list(dict.fromkeys(found))

    def arguments(self, call: ast.Call) -> list[str | None] | None:
        """``args`` of ``runner.invoke(cli, args)`` or ``cli.main(args)``."""
        method = call.func.attr if isinstance(call.func, ast.Attribute) else None
        if method not in ("invoke", "main"):
            return None
        rest = call.args[1:] if method == "invoke" else call.args
        value = rest[0] if rest else next(
            (k.value for k in call.keywords if k.arg == "args"), None)
        if isinstance(value, ast.Name):
            values = self.names.bindings(value)
            value = values[0] if len(values) == 1 else None
        if isinstance(value, (ast.List, ast.Tuple)):
            return [self.names.string(item) for item in value.elts]
        if (text := self.names.string(value)) is not None:
            try:
                return shlex.split(text)
            except ValueError:
                return None
        return None

    def uses(self, function: ast.AST, start: list | None = None,
             ) -> tuple[list[Use], list[tuple[int, ast.AST, bool]]]:
        """Every name used in a function, annotations aside, and the
        functions of this file it calls or passes on, each with a line
        and whether it runs.

        A function defined inside counts as run if decorated: most are
        commands, which ``invoke`` reaches by other names.
        ``start`` limits the search to some parts of the function.
        """
        found, helpers = [], []
        inside = self.qualnames.get(function, "")
        work: list[tuple[ast.AST, str, list | None]] = \
            [(function, "reference", None)] if start is None else start
        called = {}  # functions of the calls seen -> the calls
        while work:
            node, via, arguments = work.pop()
            if isinstance(node, (ast.Name, ast.Attribute)):
                if isinstance(node.ctx, ast.Load):
                    consumed = called.get(node, node) in self.consumed
                    dormant = node in self.dormant
                    if targets := self.targets(node):
                        name = node.id if isinstance(node, ast.Name) else node.attr
                        runs = via in ("call", "applied", "invoked")
                        found.append(Use(node.lineno, "call" if runs else via,
                                         targets, arguments,
                                         name if via == "call" or node in called else None,
                                         consumed, dormant))
                    helpers += [
                        (node.lineno, helper, certain and via in ("call", "applied", "invoked")
                         and not dormant and (consumed or not self.is_lazy(helper)))
                        for helper, certain in self.helpers(targets, inside)]
                while isinstance(node, ast.Attribute):
                    node = node.value
                if not isinstance(node, ast.Name):
                    work.append((node, "reference", None))
                continue
            children = list(ast.iter_child_nodes(node))
            if isinstance(node, _FUNCTIONS) and node is not function:
                if node.decorator_list:
                    helpers.append((node.lineno, node, True))
                children = [*node.decorator_list, *node.args.defaults,
                            *filter(None, node.args.kw_defaults)]
            if isinstance(node, ast.Call):
                given = self.arguments(node)
                command = None if given is None else \
                    node.args[0] if node.func.attr == "invoke" and node.args else node.func
                called[node.func] = node
                invoked = node.args[0] if node.args and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "invoke" else None
                for child in children:
                    work.append((child, "invoked" if child is invoked else
                                 "reference" if child is not node.func else
                                 "decorator" if via == "decorator" else "call",
                                 given if child is command else None))
                continue
            skipped = {id(getattr(node, name, None))
                       for name in ("annotation", "returns")}
            # Decorating with ``@name`` calls it.
            applied = {id(part) for part in getattr(node, "decorator_list", ())}
            work += [(child, "applied" if id(child) in applied
                      and not isinstance(child, ast.Call) else "reference", None)
                     for child in children if id(child) not in skipped]
        return found, helpers

    def helpers(self, targets: list[str], function: str) -> Iterator[tuple[ast.AST, bool]]:
        """Functions of this file that using ``targets`` may run, and
        whether calling these is sure to.

        A class runs its ``__init__``; one defined in ``function`` is
        taken to have every method used, as it is often handed on.
        """
        for target in targets:
            # The result of an earlier call does not run it again.
            if not target.startswith(":") or target.endswith("()"):
                continue
            nodes = self.members(target[1:])
            qualname = self.qualnames[nodes[0]] if nodes else ""
            inside = qualname.startswith(f"{function}.")
            if not inside and (len(targets) > 1 or len(nodes) > 1):
                continue  # which one is meant is unknown
            for node in nodes:
                if isinstance(node, _FUNCTIONS):
                    yield node, True
                else:
                    yield from ((n, True) for n in self.members(f"{qualname}.__init__"))
                    if inside:
                        yield from ((n, False) for n in node.body if isinstance(n, _FUNCTIONS))

    def members(self, target: str, depth: int = 0) -> list[ast.AST]:
        """Definitions of ``name`` or ``Class.method``, bases in this
        file included."""
        if depth > _MAX_DEPTH:
            return []
        owner, _, name = target.rpartition(".")
        is_instance, owner = owner.endswith("()"), owner.removesuffix("()")
        parent = self.nodes.get(owner, [None])[-1]
        if is_instance and not isinstance(parent, ast.ClassDef):
            return []  # only a class has methods to run
        if nodes := self.nodes.get(f"{owner}.{name}" if owner else name):
            return nodes
        for base in parent.bases if isinstance(parent, ast.ClassDef) else ():
            for found in self.targets(base):
                if found.startswith(":") and (
                        nodes := self.members(f"{found[1:]}.{name}", depth + 1)):
                    return nodes
        return []

    def own_uses(self, node: ast.AST) -> list[Use]:
        """What code other than a test uses itself."""
        if isinstance(node, ast.ClassDef):
            start = [(base, "base", None) for base in node.bases]
            # Methods and inner classes speak for themselves.
            parts = [*(k.value for k in node.keywords), *(
                part for part in node.body if not isinstance(part, (*_FUNCTIONS, ast.ClassDef)))]
        elif isinstance(node, _FUNCTIONS):
            start, parts = [], [node.args, *node.body]
        else:
            return self.uses(node)[0]
        start += [(part, "reference", None) for part in parts]
        start += [(decorator, "decorator", None) for decorator in node.decorator_list]
        return self.uses(node, start)[0]

    def test_uses(self, test: ast.AST) -> list[Use]:
        """What a test uses, itself or through helpers in its file."""
        found = []
        inside = f"{self.qualnames[test]}."
        seen = {(test, True)}
        work: list[tuple[ast.AST, int | None, bool]] = [(test, None, True)]
        while work:
            function, line, runs = work.pop(0)
            if function not in self._used:
                self._used[function] = self.uses(function)
            uses, helpers = self._used[function]
            for use in uses:
                if line is not None or not runs:
                    use = replace(use, line=line or use.line,
                                  helper="run" if runs else "passed")
                found.append(use)
            for used_at, helper, run in sorted(helpers, key=lambda item: item[0]):
                run = run and runs
                if (helper, run) not in seen and (helper, True) not in seen:
                    seen.add((helper, run))
                    own = line is None and self.qualnames[helper].startswith(inside)
                    work.append((helper, None if own else line or used_at, run))
        return found


def is_overload(node: ast.AST, names: Names) -> bool:
    return any(names.resolve(d) in ("typing.overload", "typing_extensions.overload")
               for d in node.decorator_list)


def collect(definitions: list, names: Names, tests: Iterable[int], commands: list[Command],
            scripts: Iterable[tuple[int, ast.AST]] = ()) -> Module:
    """``definitions`` is the visitor's list; ``tests`` indexes into it.
    ``scripts`` are atoms that run on their own, with their code."""
    reader = _Reader(definitions, names)
    module = Module(commands=commands)
    for index, (qualname, node, _in_class) in enumerate(definitions):
        if is_overload(node, names):
            continue  # only for type checkers; never what a call reaches
        module.definitions.setdefault(qualname, []).append(index)
        if isinstance(node, ast.ClassDef):
            module.classes[index] = [t for base in node.bases for t in reader.targets(base)]
        elif any(ast.unparse(d).endswith("property") for d in node.decorator_list):
            module.properties.add(index)
        if reader.is_lazy(node):
            module.lazy.add(index)
    for name, values in names.module_bindings().items():
        values = [v for v in values if v not in reader.qualnames]
        if name == "*":
            module.stars = [value.removesuffix("*") for value in values]
        elif targets := reader.bound(values):
            module.exports[name] = targets
    for index in tests:
        module.uses[index] = reader.test_uses(definitions[index][1])
    for index, node in [*((i, d[1]) for i, d in enumerate(definitions)), *scripts]:
        if index not in module.uses:
            module.others[index] = reader.own_uses(node)
    for command in commands:
        if command.parent_node is not None:
            command.parent = reader.targets(command.parent_node)
            command.parent_node = None
    for node in names.expressions:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "add_command" and node.args:
            name = node.args[1] if len(node.args) > 1 else next(
                (k.value for k in node.keywords if k.arg == "name"), None)
            text = names.string(name)
            if name is None or text is not None:
                module.attached.append((reader.targets(node.func.value),
                                        reader.targets(node.args[0]), text))
    return module


# --- following references across files --------------------------------

class _Resolver:
    def __init__(self, modules: dict[str, Module], duplicates: dict[str, str]) -> None:
        self.modules, self.duplicates = modules, duplicates
        self._answers: dict[tuple[str, str], set[Key]] = {}
        self._stars: dict[tuple[str, str], list[tuple[str, bool]]] = {}
        self.places: dict[str, str] = {}  # path without ".py" or "/__init__.py" -> path
        self.named: dict[str, list[str]] = {}  # dotted name -> paths
        paths = [*modules, *duplicates]
        packages = {path.removesuffix("/__init__.py") for path in paths
                    if path.endswith("/__init__.py")}
        for path in paths:
            place = path.removesuffix(".py").removesuffix("/__init__")
            self.places[place] = path
            parts = place.split("/")
            # Inside a package a module is only importable from its root;
            # which directory above that is on sys.path is not known.
            start = len(parts) - 1
            while start and "/".join(parts[:start]) in packages:
                start -= 1
            for first in range(start, -1, -1):
                self.named.setdefault(".".join(parts[first:]), []).append(path)

    def find(self, target: str, path: str) -> set[Key]:
        """Definitions a reference written in ``path`` leads to."""
        query = (target, path)
        if query not in self._answers:
            self._found: dict[tuple[str, str], tuple[int, set[Key]]] = {}
            self._steps = 0
            found = self._find(target, path, 0)
            # With steps left out, what was found may not be all.
            self._answers[query] = found if self._steps <= _MAX_STEPS else set()
        return self._answers[query]

    def _find(self, target: str, path: str, depth: int) -> set[Key]:
        # Modules may import each other, so a step is taken again only
        # from nearer by, as the first time may have ended too deep.
        step = (target, path)
        if step not in self._found or self._found[step][0] > depth:
            self._found[step] = (depth, set())
            self._steps += 1
            if depth <= _MAX_DEPTH and self._steps <= _MAX_STEPS:
                self._found[step] = (depth, self._follow(target, path, depth))
        return self._found[step][1]

    def _follow(self, target: str, path: str, depth: int) -> set[Key]:
        if target.startswith(":"):
            return self._member(path, target[1:].split("."), depth)
        level = len(target) - len(target.lstrip("."))
        parts = [part for part in target[level:].split(".") if part]
        clean = next((i for i, part in enumerate(parts) if part.endswith("()")), len(parts))
        found: set[Key] = set()
        for size in range(clean, -1 if level else 0, -1):
            for place in self._modules(parts[:size], level, path):
                # With nothing left it is the module itself, unless its
                # package binds the name to something else.
                if size < len(parts):
                    found |= self._member(place, parts[size:], depth)
            if found:
                break
        return found

    def _modules(self, parts: list[str], level: int, path: str) -> list[str]:
        if level:
            base = path.split("/")[:-level]
            if len(path.split("/")) < level:
                return []
            place = "/".join(base + parts)
            found = [self.places[place]] if place in self.places else []
        else:
            found = self.named.get(".".join(parts), [])
            if len(parts) == 1 and parts[0] in sys.stdlib_module_names:
                return []
            # Projects in one repository may share module names: take the
            # one nearest to the importing file.
            def nearness(other: str) -> int:
                pairs = zip(path.split("/")[:-1], other.split("/")[:-1])
                return next((i for i, (a, b) in enumerate(pairs) if a != b),
                            min(path.count("/"), other.count("/")))
            best = max(map(nearness, found), default=0)
            found = [other for other in found if nearness(other) == best]
        return found

    def _starred(self, path: str, name: str) -> list[tuple[str, bool]]:
        """Where ``import *`` in ``path`` takes ``name`` from: modules
        that bind it themselves, or (True) the submodule of that name.

        Going from module to module, rather than from name to name, ends
        even when a package and its modules star-import each other."""
        key = (path, name)
        if key not in self._stars:
            self._stars[key] = found = []
            seen, waiting = {path}, [path]
            for place in waiting:
                module = self.modules.get(self.duplicates.get(place, place))
                for star in module.stars if module else ():
                    level = len(star) - len(star.lstrip("."))
                    parts = [part for part in star[level:].split(".") if part]
                    for source in self._modules(parts, level, place):
                        if source in seen:
                            continue
                        seen.add(source)
                        other = self.modules.get(self.duplicates.get(source, source))
                        submodule = self.places.get(f"{source.removesuffix('/__init__.py')}/{name}")
                        if other and (name in other.definitions or name in other.exports):
                            found.append((source, False))
                        elif submodule and source.endswith("/__init__.py"):
                            found.append((submodule, True))
                        else:
                            waiting.append(source)
        return self._stars[key]

    def _member(self, path: str, parts: list[str], depth: int) -> set[Key]:
        # A duplicate shares the atoms of the file kept in its place, but
        # its relative imports start from where it is.
        kept = self.duplicates.get(path, path)
        module = self.modules.get(kept)
        if module is None:
            return set()
        names = [part.removesuffix("()") for part in parts]
        # Only what a class returns is known to have the names inside it.
        longest = next((size for size in range(1, len(parts))
                        if parts[size - 1].endswith("()") and not any(
                            index in module.classes for index in
                            module.definitions.get(".".join(names[:size]), ()))), len(parts))
        for size in range(longest, 0, -1):
            indexes = module.definitions.get(".".join(names[:size]))
            if not indexes:
                continue
            here = {(kept, index) for index in indexes}
            if size == len(parts):
                return here
            # Of an instance only a method found is certain; anything
            # else may be data. ``Class.attr`` still uses the class.
            instance = any(part.endswith("()") for part in parts[:size])
            call = "()" if instance else ""
            inherited = {
                key for index in indexes for base in module.classes.get(index, ())
                for key in self._find(".".join([base + call, *parts[size:]]), path, depth + 1)}
            return inherited or (set() if instance else here)
        targets = module.exports.get(names[0])
        if targets is None:
            found = set()
            for place, is_module in self._starred(path, names[0]):
                if not is_module:
                    found |= self._member(place, parts, depth + 1)
                elif len(parts) > 1:
                    found |= self._member(place, parts[1:], depth + 1)
            return found
        call = "()" if parts[0].endswith("()") else ""
        return {key for target in targets
                for key in self._find(".".join([target + call, *parts[1:]]), path, depth + 1)}


def _is_flag(parameter: dict) -> bool | None:
    """Whether an option takes no value; None if that is not certain."""
    settings = parameter["constraints"]
    if parameter["kind"] != "option":
        return parameter["kind"] != "password_option"
    if any("/" in name for name in parameter["declarations"]):
        return True
    for key in ("is_flag", "count"):
        if key in settings:
            return {"True": True, "False": False}.get(settings[key])
    if "flag_value" in settings:
        return True
    return None if "**" in settings else False


def _value_count(settings: dict[str, str]) -> int | None:
    """How many values an option takes each time; None if not certain."""
    if "nargs" in settings:
        return int(settings["nargs"]) if settings["nargs"].isdigit() else None
    given = settings.get("type", "None")
    try:
        type_, default = (ast.parse(text, mode="eval").body
                          for text in (given, settings.get("default", "None")))
    except SyntaxError:
        return None
    if isinstance(type_, ast.Call) and given.partition("(")[0] in ("click.Tuple", "Tuple"):
        type_ = type_.args[0] if type_.args else None
        if not isinstance(type_, (ast.Tuple, ast.List)):
            return None
    if isinstance(type_, (ast.Tuple, ast.List)):
        return len(type_.elts)
    if isinstance(type_, ast.Name) and type_.id not in ("str", "int", "float", "bool"):
        return None  # may name a tuple
    # Without a type, click takes it from a default such as [(1, 2)].
    if given == "None" and isinstance(default, (ast.Tuple, ast.List)) and any(
            not isinstance(item, ast.Constant) for item in default.elts):
        return None
    return 1


def _subcommand(arguments: list[str | None], command: Command) -> tuple[str, list] | None:
    """(first argument that is no option of the group, those after it)."""
    if any(p["kind"] == "argument" for p in command.parameters):
        return None
    position = 0
    while position < len(arguments):
        text = arguments[position]
        position += 1
        if text is None:
            return None
        if not text.startswith("-"):
            return text, arguments[position:]
        name, given, _ = text.partition("=")
        option = next((p for p in command.parameters if any(
            name in re.split(r"\s*/\s*", declared) for declared in p["declarations"])), None)
        flag = _is_flag(option) if option else None
        if flag is None:
            return None
        if not flag:
            count = _value_count(option["constraints"])
            if count is None:
                return None
            position += count - bool(given)  # "--pair=a b" gives two
    return None


def link_uses(modules: dict[str, Module], duplicates: dict[str, str],
              ) -> tuple[dict[Key, list[Link]], Counter]:
    """Links of every atom, in the order it uses the targets; then how
    many calls they explain, by (path, atom, line, name as written).

    What is defined among the tests themselves (helpers, fixtures) is
    not a target of a test.
    """
    resolver = _Resolver(modules, duplicates)
    commands: dict[Key, list[tuple[Key, Command]]] = {}
    children: dict[Key, dict[str, set[Key]]] = {}
    for path, module in modules.items():
        for command in module.commands:
            function = (path, command.function)
            commands.setdefault(function, []).append(((path, command.interface), command))
            for target in command.parent:
                for group in resolver.find(target, path):
                    children.setdefault(group, {}).setdefault(
                        command.name, set()).add(function)
    for path, module in modules.items():
        for groups, added, name in module.attached:
            for function in {k for target in added for k in resolver.find(target, path)}:
                names = [name] if name else [c.name for _, c in commands.get(function, ())]
                for group in {k for target in groups for k in resolver.find(target, path)}:
                    for each in names:
                        children.setdefault(group, {}).setdefault(each, set()).add(function)

    def is_test_code(path: str) -> bool:
        *directories, name = path.split("/")
        return bool(modules[path].uses) or name == "conftest.py" \
            or bool({"test", "tests"} & set(directories))

    test_code = {path for path in modules if is_test_code(path)}

    def reached(use: Use, path: str) -> Iterator[tuple[set[Key], bool]]:
        """Targets, step by step from group to subcommand, and whether
        the arguments given let these run."""
        found = {key for target in use.targets if not target.endswith("()")
                 for key in resolver.find(target, path)}
        arguments = use.arguments
        while found:
            step, further = None, set()
            if arguments is not None and len(found) == 1:
                group, = found
                step = next((_subcommand(arguments, command)
                             for _, command in commands.get(group, ())), None)
                if step:
                    further = children.get(group, {}).get(step[0], set())
            # Without a subcommand most groups only print their help.
            yield found, bool(further) or arguments is None or not (
                {"--help", "--version"} & set(arguments) or found & children.keys())
            if step:
                arguments = step[1]
            found = further

    def is_member_unknown(use: Use, path: str, found: set[Key]) -> bool:
        """Whether ``Class.name()`` led only as far as the class."""
        owners = [target.rpartition(".")[0] for target in use.targets
                  if target.endswith(f".{use.called}")]
        return any(owner and resolver.find(owner, path) == found for owner in owners)

    def test_via(use: Use, path: str, found: set[Key], may_run: bool) -> str:
        """``call`` or ``helper`` if a test runs the targets."""
        if use.via == "call":
            runs = may_run and (not is_member_unknown(use, path, found) or (
                use.called in ("main", "callback") and found <= commands.keys()))
        else:  # reading a property of an instance
            runs = all(index in modules[file].properties for file, index in found) \
                and all(target.rpartition(".")[0].endswith("()") for target in use.targets)
        if not use.consumed and any(index in modules[file].lazy for file, index in found
                                    if (file, index) not in commands):
            runs = False
        if not runs or use.dormant or use.helper == "passed":
            return "reference"
        return "helper" if use.helper else "call"

    links: dict[Key, list[Link]] = {}
    explained: Counter = Counter()
    for path, module in modules.items():
        for source, uses in [*module.uses.items(), *module.others.items()]:
            is_test = source in module.uses
            best: dict[Key, Link] = {}
            for use in sorted(uses, key=lambda use: (use.helper is not None, use.line)):
                for step, (found, may_run) in enumerate(reached(use, path)):
                    if use.called and use.helper is None and not step \
                            and not is_member_unknown(use, path, found) \
                            and not (is_test and all(key[0] in test_code for key in found)):
                        explained[path, source, use.line, use.called] += 1
                    via = test_via(use, path, found, may_run) if is_test else use.via
                    for key in sorted(found):
                        if is_test and key[0] in test_code:
                            continue
                        for target in [key, *(item for item, _ in commands.get(key, ()))]:
                            link = Link(target, use.line, via, len(found))
                            old = best.get(target)
                            if old is None or link.candidates < old.candidates or (
                                    is_test and link.candidates == old.candidates
                                    and old.via == "reference" != via):
                                best[target] = link
            links[path, source] = list(best.values())
    return links, explained
