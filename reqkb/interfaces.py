"""Interfaces declared in Python source: click commands and environment
variables (docs/atom-index.md).

Everything is read from the syntax tree; nothing is imported or run.
Only forms that can be traced to ``click`` or ``os`` count. Constraints
are kept as source text, and what depends on run-time values is named
in ``missing`` instead of being guessed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

DYNAMIC = "<dynamic>"  # stands in for a name only known at run time
# Packages offering click's decorators under click's names.
_CLICK = {"click", "rich_click", "asyncclick"}
# Decorator -> the declaration it uses when none is given.
_PARAMETERS = {"option": None, "argument": None, "version_option": "--version",
               "help_option": "--help", "password_option": "--password",
               "confirmation_option": "--yes"}
_NO_PARAMETERS = {"click.pass_context", "click.pass_obj", "functools.wraps"}
# click 8.2 drops these endings from names it derives; older ones keep them.
_NAME_SUFFIXES = {"command", "cmd", "group", "grp"}
_ENVIRON_METHODS = {"get": "read", "pop": "delete", "setdefault": "write"}


@dataclass
class Interface:
    type: str  # command, group or environment
    name: str
    start_line: int
    end_line: int
    signature: str
    owner: int | None  # index of the enclosing or decorated definition
    details: dict
    missing: list[str] = field(default_factory=list)


def _wrapper_keeps_parameters(function: ast.AST | None) -> bool | None:
    """Whether a decorator that only wraps a function keeps what click
    recorded on it; None if it may do anything else.

    Recognised: an inner function, optionally ``@functools.wraps(f)``,
    then assignments to its dunder attributes, then its return. Only
    ``wraps`` copies the parameters declared below the decorator.
    """
    if not (isinstance(function, ast.FunctionDef) and len(function.args.args) == 1):
        return None
    body = function.body
    if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]  # docstring
    if len(body) < 2 or not isinstance(body[0], ast.FunctionDef):
        return None
    inner, *assignments, last = body
    if not (isinstance(last, ast.Return) and isinstance(last.value, ast.Name)
            and last.value.id == inner.name):
        return None
    for node in assignments:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and re.fullmatch(rf"{inner.name}\.__(name|qualname|doc|module)__",
                                 ast.unparse(node.targets[0]))):
            return None
    wrapped = function.args.args[0].arg
    decorators = [ast.unparse(node) for node in inner.decorator_list]
    if decorators in ([f"functools.wraps({wrapped})"], [f"wraps({wrapped})"]):
        return True
    return None if decorators else False


class _Scope:
    def __init__(self, kind: str, parent: "_Scope | None") -> None:
        self.kind, self.parent = kind, parent  # module, function, class or inner
        self.bindings: dict[str, list[ast.AST | str]] = {}
        self.redirected: dict[str, str] = {}  # name -> "global" or "nonlocal"


class _Names:
    """What the names of one module refer to, as far as it is certain.

    Follows Python's scoping. A binding is the dotted name of an import,
    or the node that made it: an assigned value, a definition, or
    anything else, whose value is then unknown.
    """

    def __init__(self, tree: ast.Module) -> None:
        self.modules: set[str] = set()
        self._scope_of: dict[ast.Name, _Scope] = {}
        module = _Scope("module", None)
        bound: list[tuple[_Scope, str, ast.AST | str]] = []
        # Explicit stack: valid code can nest deeper than recursion allows.
        work: list[tuple[ast.AST, _Scope]] = [(tree, module)]
        while work:
            node, scope = work.pop()
            inner = scope
            outside: list[ast.AST | None] = []  # evaluated in the outer scope
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                inner = _Scope("function", scope)
                outside = [*node.args.defaults, *node.args.kw_defaults,
                           *getattr(node, "decorator_list", ())]
                if not isinstance(node, ast.Lambda):
                    bound.append((scope, node.name, node))
            elif isinstance(node, ast.ClassDef):
                inner = _Scope("class", scope)
                outside = [*node.decorator_list, *node.bases, *node.keywords]
                bound.append((scope, node.name, node))
            elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                inner = _Scope("inner", scope)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.modules.add(top)
                    bound.append((scope, alias.asname or top,
                                  self._canonical(alias.name if alias.asname else top)))
            elif isinstance(node, ast.ImportFrom):
                source = "." * node.level + (node.module or "")
                if node.level == 0:
                    self.modules.add(source.split(".")[0])
                for alias in node.names:
                    bound.append((scope, alias.asname or alias.name,
                                  self._canonical(f"{source}.{alias.name}")))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                for name in node.names:
                    scope.redirected[name] = type(node).__name__.lower()
            elif isinstance(node, ast.arg):
                bound.append((scope, node.arg, node))
            elif isinstance(node, ast.Name):
                self._scope_of[node] = scope
                if not isinstance(node.ctx, ast.Load):
                    bound.append((scope, node.id, node))
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
                bound.append((scope, node.name, node))
            elif isinstance(node, ast.MatchMapping) and node.rest:
                bound.append((scope, node.rest, node))
            target = node.targets[0] if isinstance(node, ast.Assign) \
                and len(node.targets) == 1 else getattr(node, "target", None)
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) \
                    and isinstance(target, ast.Name):
                if node.value is not None:
                    home = scope
                    while isinstance(node, ast.NamedExpr) and home.kind == "inner":
                        home = home.parent
                    bound.append((home, target.id, node.value))
                    work.append((node.value, scope))
                continue
            skip = {id(child) for child in outside}
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.arguments):
                    for argument in ast.iter_child_nodes(child):
                        work.append((argument, scope if id(argument) in skip else inner))
                else:
                    work.append((child, scope if id(child) in skip else inner))
        nonlocals = []
        for scope, name, value in bound:
            redirect = scope.redirected.get(name)
            if redirect == "nonlocal":
                nonlocals.append((scope, name, value))
            else:
                home = module if redirect else scope
                home.bindings.setdefault(name, []).append(value)
        for scope, name, value in nonlocals:
            self._find(name, scope).append(value)
        self._module = module

    @staticmethod
    def _canonical(target: str) -> str:
        top, _, rest = target.partition(".")
        if top in _CLICK:
            return f"click.{rest}" if rest else "click"
        return target

    def _find(self, name: str, scope: _Scope) -> list[ast.AST | str]:
        redirect = scope.redirected.get(name)
        if redirect == "global":
            return self._module.bindings.get(name, [])
        current = scope.parent if redirect else scope
        while current is not None:
            # A class body is invisible to the functions inside it.
            if name in current.bindings and (current is scope or current.kind != "class"):
                return current.bindings[name]
            current = current.parent
        return []

    def bindings(self, node: ast.expr) -> list[ast.AST | str]:
        """Everything a name may stand for, less ``= None`` placeholders."""
        if not isinstance(node, ast.Name) or node not in self._scope_of:
            return []
        found = self._find(node.id, self._scope_of[node])
        return [value for value in found
                if not (isinstance(value, ast.Constant) and value.value is None)]

    def resolve(self, node: ast.expr) -> str | None:
        """Dotted name of an imported object, e.g. ``click.option``."""
        if isinstance(node, ast.Attribute):
            base = self.resolve(node.value)
            return f"{base}.{node.attr}" if base else None
        targets = self.bindings(node)
        same = targets and all(target == targets[0] for target in targets)
        return targets[0] if same and isinstance(targets[0], str) else None

    def string(self, node: ast.expr | None) -> str | None:
        """Text of a literal, or of a name only ever bound to one."""
        values = self.bindings(node) if isinstance(node, ast.Name) else [node]
        if len(values) == 1 and isinstance(values[0], ast.Constant) \
                and isinstance(values[0].value, str):
            return values[0].value
        return None

    def definition(self, node: ast.expr) -> ast.AST | None:
        """The function a name certainly refers to."""
        values = self.bindings(node)
        if len(values) == 1 and isinstance(values[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
            return values[0]
        return None

    def is_click_group(self, node: ast.expr) -> bool:
        """Whether ``node.command`` can only sensibly be click's.

        Groups are often imported from another file, so any object goes
        in a file using click, except one built by another package.
        """
        if isinstance(node, ast.Attribute) and node.attr == "cli":
            return bool(self.modules & (_CLICK | {"flask"}))  # Flask's app.cli
        if not self.modules & _CLICK:
            return False
        while isinstance(node, ast.Attribute):
            node = node.value
        if not isinstance(node, ast.Name):
            return False
        makers = [self.resolve(value.func) for value in self.bindings(node)
                  if isinstance(value, ast.Call)]
        return all(maker is None or maker.startswith(("click.", ".")) for maker in makers)

    def is_command_object(self, node: ast.expr) -> bool:
        """Whether a name is a command declared or built in this file."""
        def is_command(value) -> bool:
            if isinstance(value, ast.Call):
                return self.resolve(value.func) in ("click.Command", "click.Group")
            return any(_is_command(_split(decorator)[0], self)
                       for decorator in getattr(value, "decorator_list", ()))

        values = self.bindings(node)
        return bool(values) and all(map(is_command, values))


def _source(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except (RecursionError, MemoryError):
        return DYNAMIC


def _split(decorator: ast.expr) -> tuple[ast.expr, list[ast.expr], list[ast.keyword]]:
    if isinstance(decorator, ast.Call):
        return decorator.func, decorator.args, decorator.keywords
    return decorator, [], []


def _command_name(function: str, args: list, keywords: list,
                  names: _Names) -> tuple[str, bool]:
    """(name, whether it is certain) as click would derive it."""
    given = args[0] if args else next((k.value for k in keywords if k.arg == "name"), None)
    if given is not None and not (isinstance(given, ast.Constant) and given.value is None):
        name = names.string(given)
        return (DYNAMIC, False) if name is None else (name, True)
    name = function.lower().replace("_", "-")
    left, dash, suffix = name.rpartition("-")
    shortened = bool(dash) and suffix in _NAME_SUFFIXES
    unpacked = any(k.arg is None for k in keywords)  # **settings may hold a name
    return left if shortened else name, not shortened and not unpacked


def _parameters(function: ast.AST, names: _Names) -> tuple[list[dict], list[str]]:
    """(parameters in click's order, decorators that may add others)."""
    parameters, unknown = [], []
    for position, decorator in enumerate(function.decorator_list):
        target, args, keywords = _split(decorator)
        resolved = names.resolve(target)
        kind = resolved.rpartition(".")[2] if resolved else ""
        if resolved == f"click.{kind}" and kind in _PARAMETERS:
            if kind == "version_option":
                args = args[1:]  # the first one is the version
            declarations = [names.string(arg) for arg in args]
            if None in declarations or any(k.arg is None for k in keywords):
                unknown.append(_source(decorator))
            parameters.append({
                "kind": kind,
                "declarations": [text if text is not None else _source(arg)
                                 for text, arg in zip(declarations, args)]
                or [default for default in [_PARAMETERS[kind]] if default],
                "constraints": {k.arg or "**": _source(k.value) for k in keywords},
            })
        elif resolved in _NO_PARAMETERS or _is_command(target, names):
            continue
        else:
            keeps = _wrapper_keeps_parameters(names.definition(decorator))
            below = function.decorator_list[position + 1:]
            if keeps is None or not keeps and any(
                    _adds_parameters(node, names) for node in below):
                unknown.append(_source(target))
    return parameters, unknown


def _adds_parameters(decorator: ast.expr, names: _Names) -> bool:
    resolved = names.resolve(_split(decorator)[0]) or ""
    return resolved.startswith("click.") and resolved[len("click."):] in _PARAMETERS


def _is_command(target: ast.expr, names: _Names) -> bool:
    if names.resolve(target) in ("click.command", "click.group"):
        return True
    return isinstance(target, ast.Attribute) and target.attr in ("command", "group") \
        and names.resolve(target.value) != "click" and names.is_click_group(target.value)


def _commands(definitions: list, names: _Names) -> Iterator[Interface]:
    for index, (_, node, _in_class) in enumerate(definitions):
        if isinstance(node, ast.ClassDef):
            continue
        for decorator in node.decorator_list:
            target, args, keywords = _split(decorator)
            if not _is_command(target, names):
                continue
            resolved = names.resolve(target)
            is_method = resolved not in ("click.command", "click.group")
            type_ = target.attr if is_method else resolved.partition(".")[2]
            name, certain = _command_name(node.name, args, keywords, names)
            parameters, unknown = _parameters(node, names)
            if any(k.arg in ("params", None) for k in keywords):
                unknown.append(_source(decorator))
            missing = ["output", "tests"]
            if not certain:
                missing.append("name")
            if not is_method:
                missing.append("parent")  # add_command may attach it anywhere
            if unknown:
                missing.append("parameters")
            shown = [p["declarations"][0] for p in parameters if p["declarations"]]
            yield Interface(
                type_, name,
                min(d.lineno for d in node.decorator_list), node.end_lineno,
                " ".join([name, *shown]), index,
                {"parent": _source(target.value) if is_method else None,
                 "parameters": parameters,
                 "settings": {k.arg or "**": _source(k.value)
                              for k in keywords if k.arg != "name"},
                 "unread_decorators": unknown},
                missing)


def _environment_access(node: ast.AST, names: _Names):
    """(name expression, access, default) of one use, or None."""
    if isinstance(node, ast.Call):
        target = names.resolve(node.func)
        if target == "os.getenv":
            access = "read"
        elif target and target.startswith("os.environ."):
            access = _ENVIRON_METHODS.get(target.rpartition(".")[2])
        else:
            return None
        named = {k.arg: k.value for k in node.keywords}
        key = node.args[0] if node.args else named.get("key")
        default = node.args[1] if len(node.args) > 1 else named.get("default")
        return (key, access, default) if access and key is not None else None
    if isinstance(node, ast.Subscript) and names.resolve(node.value) == "os.environ":
        access = {ast.Store: "write", ast.Del: "delete"}.get(type(node.ctx), "read")
        return node.slice, access, None
    if isinstance(node, ast.Compare) and len(node.ops) == 1 \
            and isinstance(node.ops[0], (ast.In, ast.NotIn)) \
            and names.resolve(node.comparators[0]) == "os.environ":
        return node.left, "check", None
    return None


def _takes_envvar(call: ast.Call, names: _Names) -> bool:
    target = names.resolve(call.func) or ""
    top, _, name = target.partition(".")
    return top == "click" and (name in _PARAMETERS or name in ("Option", "Argument"))


def _takes_envvar_prefix(call: ast.Call, names: _Names) -> bool:
    """``cli(...)``, ``cli.main(...)``, ``runner.invoke(cli, ...)`` or
    ``click.Context(...)``, for a command this file declares."""
    function = call.func
    if names.resolve(function) == "click.Context" or names.is_command_object(function):
        return True
    if not isinstance(function, ast.Attribute):
        return False
    if function.attr in ("main", "make_context"):
        return names.is_command_object(function.value)
    return function.attr == "invoke" and bool(call.args) \
        and names.is_command_object(call.args[0])


def _prefix_setting(call: ast.Call, names: _Names) -> ast.expr | None:
    """The prefix in ``context_settings={...}`` or ``dict(...)`` of a command."""
    if not (_is_command(call.func, names)
            or names.resolve(call.func) in ("click.Command", "click.Group")):
        return None
    settings = next((k.value for k in call.keywords if k.arg == "context_settings"), None)
    if isinstance(settings, ast.Name):
        values = names.bindings(settings)
        settings = values[0] if len(values) == 1 else None
    if isinstance(settings, ast.Dict):
        pairs = [(names.string(key), value)
                 for key, value in zip(settings.keys, settings.values) if key is not None]
    elif isinstance(settings, ast.Call) and _source(settings.func) == "dict":
        pairs = [(k.arg, k.value) for k in settings.keywords]
    else:
        return None
    return next((value for key, value in pairs if key == "auto_envvar_prefix"), None)


def _environment(tree: ast.Module, names: _Names) -> Iterator[Interface]:
    def found(node, key, access, default=None, name=None):
        name = name or names.string(key)
        missing = ["tests"] if name else ["tests", "name"]
        return Interface(
            "environment", name or DYNAMIC, node.lineno, node.end_lineno, _source(node), None,
            {"access": access, "expression": _source(key),
             "default": _source(default) if default is not None else None}, missing)

    def found_prefix(node):
        prefix = names.string(node)
        return found(node, node, "click-prefix", name=f"{prefix}_*" if prefix else None)

    uses_click = bool(names.modules & _CLICK)
    shared = set()  # settings several commands use count once
    for node in ast.walk(tree):
        use = _environment_access(node, names)
        if use:
            yield found(node, use[0], use[1], use[2])
        if not (uses_click and isinstance(node, ast.Call)):
            continue
        setting = _prefix_setting(node, names)
        if setting is not None and setting not in shared:
            shared.add(setting)
            yield found_prefix(setting)
        for keyword in node.keywords:
            if keyword.arg == "envvar" and _takes_envvar(node, names):
                keys = keyword.value.elts if isinstance(
                    keyword.value, (ast.List, ast.Tuple)) else [keyword.value]
                for key in keys:
                    if not (isinstance(key, ast.Constant) and key.value is None):
                        yield found(keyword.value, key, "click-option")
            elif keyword.arg == "auto_envvar_prefix" and _takes_envvar_prefix(node, names):
                yield found_prefix(keyword.value)


def find_interfaces(tree: ast.Module, definitions: list) -> list[Interface]:
    """Commands and environment variables of one module, in source order.

    ``definitions`` is the visitor's list: (qualified name, node, in class).
    """
    names = _Names(tree)
    spans = [(min([node.lineno, *(d.lineno for d in node.decorator_list)]), node.end_lineno)
             for _, node, _in_class in definitions]
    result = list(_commands(definitions, names))
    for item in _environment(tree, names):
        # Definitions come parents first, so the last match is innermost.
        item.owner = max((i for i, (start, end) in enumerate(spans)
                          if start <= item.start_line and item.end_line <= end), default=None)
        result.append(item)
    return sorted(result, key=lambda item: item.start_line)
