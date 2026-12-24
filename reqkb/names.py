"""Name lookup in one Python module, following Python's scoping rules.

Everything is read from the syntax tree; nothing is imported or run.
"""

from __future__ import annotations

import ast

# Packages offering click's decorators under click's names.
CLICK = {"click", "rich_click", "asyncclick"}
# Besides calls and comparisons, what may run a coroutine or generator or
# put off running what is in it.
_RUNNING = frozenset({
    ast.Assign, ast.AsyncFor, ast.AsyncWith, ast.Await, ast.DictComp, ast.For, ast.GeneratorExp,
    ast.Lambda, ast.ListComp, ast.SetComp, ast.Starred, ast.With, ast.YieldFrom})


class _Scope:
    def __init__(self, kind: str, parent: "_Scope | None", node: ast.AST | None = None) -> None:
        self.kind, self.parent = kind, parent  # module, function, class or inner
        self.node = node  # of a function
        self.bindings: dict[str, list[ast.AST | str]] = {}
        self.redirected: dict[str, str] = {}  # name -> "global" or "nonlocal"


class Names:
    """What the names of one module refer to, as far as it is certain.

    Follows Python's scoping. A binding is the dotted name of an import,
    or the node that made it: an assigned value, a definition, or
    anything else, whose value is then unknown.
    """

    def __init__(self, tree: ast.Module) -> None:
        self.modules: set[str] = set()  # imported ones, by first part
        # Calls, subscripts and comparisons, to spare others a walk.
        self.expressions: list[ast.expr] = []
        self.running: list[ast.AST] = []  # the same for ``_RUNNING``
        self.generators: set[ast.AST] = set()  # functions that yield
        self._scope_of: dict[ast.Name, _Scope] = {}
        module = _Scope("module", None)
        bound: list[tuple[_Scope, str, ast.AST | str]] = []
        # Explicit stack: valid code can nest deeper than recursion allows.
        work: list[tuple[ast.AST, _Scope]] = [(tree, module)]
        while work:
            node, scope = work.pop()
            inner = scope
            if type(node) in _RUNNING:
                self.running.append(node)
            outside: list[ast.AST | None] = []  # evaluated in the outer scope
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                inner = _Scope("function", scope, node)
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
                                  alias.name if alias.asname else top))
            elif isinstance(node, ast.ImportFrom):
                source = "." * node.level + (node.module or "")
                joint = "." if node.module else ""
                if node.level == 0:
                    self.modules.add(source.split(".")[0])
                for alias in node.names:
                    bound.append((scope, alias.asname or alias.name,
                                  f"{source}{joint}{alias.name}"))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                for name in node.names:
                    scope.redirected[name] = type(node).__name__.lower()
            elif isinstance(node, ast.arg):
                bound.append((scope, node.arg, node))
            elif isinstance(node, (ast.Call, ast.Subscript, ast.Compare)):
                self.expressions.append(node)
            elif isinstance(node, (ast.Yield, ast.YieldFrom)):
                home = scope
                while home.kind == "inner":
                    home = home.parent
                if home.kind == "function":
                    self.generators.add(home.node)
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
        if top in CLICK:
            return f"click.{rest}" if rest else "click"
        return target

    def module_bindings(self) -> dict[str, list[ast.AST | str]]:
        return self._module.bindings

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

    def builtin(self, node: ast.expr) -> str | None:
        """The name, if nothing in the module binds it.

        Names in the annotation of an assignment have no scope here.
        """
        if not isinstance(node, ast.Name) or node not in self._scope_of \
                or self._find(node.id, self._scope_of[node]):
            return None
        return node.id

    def star_targets(self, node: ast.Name) -> list[str]:
        """What a name bound nowhere may be through ``import *``."""
        if node not in self._scope_of or self._find(node.id, self._scope_of[node]):
            return []
        return [f"{star[:-1]}{node.id}" for star in self._module.bindings.get("*", [])]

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
        targets = [self._canonical(value) if isinstance(value, str) else value
                   for value in self.bindings(node)]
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
