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


def _wrapper_keeps_parameters(function: ast.AST) -> bool | None:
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


class _Names:
    """What the names of one module refer to, as far as it is certain."""

    def __init__(self, tree: ast.Module) -> None:
        self._imports: dict[str, str] = {}
        self.modules: set[str] = set()
        bound: dict[str, int] = {}
        strings: dict[str, str] = {}
        self._made_by: dict[str, ast.expr] = {}
        self._groups: set[str] = set()  # functions declared with a group decorator
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.modules.add(top)
                    self._bind(alias.asname or top, alias.name if alias.asname else top)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    self.modules.add(node.module.split(".")[0])
                    for alias in node.names:
                        self._bind(alias.asname or alias.name, f"{node.module}.{alias.name}")
                for alias in node.names:
                    name = alias.asname or alias.name
                    bound[name] = bound.get(name, 0) + 1
            elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                bound[node.id] = bound.get(node.id, 0) + 1
            elif isinstance(node, ast.arg):
                bound[node.arg] = bound.get(node.arg, 0) + 1
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound[node.name] = bound.get(node.name, 0) + 1
                for decorator in node.decorator_list:
                    target = _split(decorator)[0]
                    if isinstance(target, ast.Attribute) and target.attr == "group" \
                            or self.resolve(target) == "click.group":
                        self._groups.add(node.name)
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) \
                    and isinstance(node.value, ast.Call):
                self._made_by[node.targets[0].id] = node.value.func
        for node in tree.body:
            target = node.targets[0] if isinstance(node, ast.Assign) \
                and len(node.targets) == 1 else getattr(node, "target", None)
            value = getattr(node, "value", None)
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(target, ast.Name) \
                    and isinstance(value, ast.Constant) and isinstance(value.value, str):
                strings[target.id] = value.value
        # A constant counts only if nothing else in the file has its name.
        self._strings = {n: v for n, v in strings.items() if bound.get(n) == 1}
        # Local decorators known to add no parameter -> do they keep them?
        self.wrappers = {
            node.name: keeps for node in tree.body
            if bound.get(getattr(node, "name", "")) == 1
            and (keeps := _wrapper_keeps_parameters(node)) is not None}

    def _bind(self, name: str, target: str) -> None:
        top, _, rest = target.partition(".")
        if top in _CLICK:
            target = f"click.{rest}" if rest else "click"
        self._imports[name] = target

    def resolve(self, node: ast.expr) -> str | None:
        """Dotted name of an imported object, e.g. ``click.option``."""
        if isinstance(node, ast.Name):
            return self._imports.get(node.id)
        if isinstance(node, ast.Attribute):
            base = self.resolve(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    def string(self, node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return self._strings.get(node.id) if isinstance(node, ast.Name) else None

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
        if node.id in self._groups:
            return True  # whatever a local variable of that name holds
        maker = self.resolve(self._made_by[node.id]) if node.id in self._made_by else None
        return maker is None or maker.startswith("click.")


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
        elif isinstance(decorator, ast.Name) and decorator.id in names.wrappers:
            if not names.wrappers[decorator.id]:
                below = function.decorator_list[position + 1:]
                if any(_adds_parameters(node, names) for node in below):
                    unknown.append(_source(target))
        else:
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


def _environment(tree: ast.Module, names: _Names) -> Iterator[Interface]:
    def found(node, key, access, default=None, name=None):
        name = name or names.string(key)
        missing = ["tests"] if name else ["tests", "name"]
        return Interface(
            "environment", name or DYNAMIC, node.lineno, node.end_lineno, _source(node), None,
            {"access": access, "expression": _source(key),
             "default": _source(default) if default is not None else None}, missing)

    uses_click = bool(names.modules & _CLICK)
    for node in ast.walk(tree):
        use = _environment_access(node, names)
        if use:
            yield found(node, use[0], use[1], use[2])
        if not (uses_click and isinstance(node, ast.Call)):
            continue
        for keyword in node.keywords:
            if keyword.arg == "envvar":
                keys = keyword.value.elts if isinstance(
                    keyword.value, (ast.List, ast.Tuple)) else [keyword.value]
                for key in keys:
                    if not (isinstance(key, ast.Constant) and key.value is None):
                        yield found(keyword.value, key, "click-option")
            elif keyword.arg == "auto_envvar_prefix":
                prefix = names.string(keyword.value)
                yield found(keyword.value, keyword.value, "click-prefix",
                            name=f"{prefix}_*" if prefix else None)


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
