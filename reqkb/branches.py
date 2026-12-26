"""Lines of a function that one call of it cannot run, as far as the
constants it passes decide the conditions there: ``save(x)`` never gets
to what ``save(x, notify=False)`` does under ``if notify:``.
"""

from __future__ import annotations

import ast
from collections.abc import Callable

from .values import FUNCTIONS, tail

UNKNOWN = object()
# What is around these takes the arguments as they are given.
_PLAIN = {"staticmethod", "classmethod", "atomic", "cache", "lru_cache", "override", "contextmanager",
          "asynccontextmanager"}
_BLOCKS = ("body", "orelse", "finalbody")


class _Name(str):
    """A member of a class, ``Mode.FAST``."""


class _Known(dict):
    """Parameters by name, and what tells two members of a class apart."""

    differ: Callable[[str, str], bool]


def skipped(call: ast.Call, function: ast.AST, bound: bool,
            differ: Callable[[str, str], bool]) -> frozenset[int]:
    """Lines of ``function`` that ``call`` cannot reach. ``bound``: its
    first parameter is not among the arguments. ``differ``: whether
    ``Mode.FAST`` and ``Mode.SAFE`` are certain to be two values."""
    known = _Known(_given(call, function, bound))
    known.differ = differ
    if not known:
        return frozenset()
    found: set[int] = set()
    _block(function.body, known, found)
    return frozenset(found)


def _constant(node: ast.expr | None) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Attribute) and tail(node.value)[:1].isupper():
        return _Name(f"{tail(node.value)}.{node.attr}")
    return UNKNOWN


def _given(call: ast.Call, function: ast.AST, bound: bool) -> dict[str, object]:
    """Parameters whose value is known all through the function."""
    if any(tail(d.func if isinstance(d, ast.Call) else d) not in _PLAIN
           for d in function.decorator_list):
        return {}
    spec = function.args
    places = [*spec.posonlyargs, *spec.args]
    values = {a.arg: _constant(d) for a, d in
              zip(places[len(places) - len(spec.defaults):], spec.defaults)}
    values |= {a.arg: _constant(d) for a, d in zip(spec.kwonlyargs, spec.kw_defaults) if d}
    if any(k.arg is None for k in call.keywords):  # **options may hold any of them
        values = {}
    for at, arg in enumerate(places[bound:]):
        if at < len(call.args):
            if isinstance(call.args[at], ast.Starred):
                for rest in places[bound + at:]:
                    values.pop(rest.arg, None)
                break
            values[arg.arg] = _constant(call.args[at])
    values |= {k.arg: _constant(k.value) for k in call.keywords if k.arg}
    names = {a.arg for a in (*places, *spec.kwonlyargs)}
    changed = {n.id for part in function.body for n in ast.walk(part)
               if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}
    # Not only assignments give a name a value.
    changed |= {name for part in function.body for n in ast.walk(part)
                for name in (getattr(n, "name", None), getattr(n, "asname", None),
                             getattr(n, "rest", None))
                if isinstance(name, str)}
    return {name: value for name, value in values.items()
            if value is not UNKNOWN and name in names - changed}


def _block(body: list[ast.stmt], known: _Known, found: set[int]) -> bool:
    """Adds what cannot run; whether nothing after the block runs."""
    for at, part in enumerate(body):
        ended = isinstance(part, (ast.Return, ast.Raise, ast.Continue, ast.Break))
        if isinstance(part, ast.If):
            holds = _value(part.test, known)
            if holds is UNKNOWN:
                ends = [_block(part.body, known, found), _block(part.orelse, known, found)]
                ended = all(ends)
            else:
                runs, not_run = (part.body, part.orelse) if holds else (part.orelse, part.body)
                # On the line of the condition it cannot be told apart.
                _add(not_run, found, part.test.end_lineno)
                ended = _block(runs, known, found)
        elif isinstance(part, (ast.With, ast.AsyncWith)):
            # It may swallow an exception raised inside.
            _block(part.body, known, found)
        elif not isinstance(part, (*FUNCTIONS, ast.ClassDef)):
            blocks = [getattr(part, name, None) for name in _BLOCKS]
            blocks += [inner.body for inner in (*getattr(part, "handlers", ()),
                                                *getattr(part, "cases", ()))]
            for block in blocks:
                if isinstance(block, list):
                    _block(block, known, found)
        if ended:
            _add(body[at + 1:], found, part.end_lineno)
            return True
    return False


def _add(parts: list[ast.stmt], found: set[int], after: int) -> None:
    for part in parts:
        found.update(range(max(part.lineno, after + 1), part.end_lineno + 1))


def _value(node: ast.expr, known: _Known) -> object:
    """True, False or ``UNKNOWN`` for a condition."""
    if isinstance(node, ast.BoolOp):
        stop = isinstance(node.op, ast.Or)
        values = [_value(part, known) for part in node.values]
        return stop if stop in [v for v in values if v is not UNKNOWN] else \
            UNKNOWN if UNKNOWN in values else not stop
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _value(node.operand, known)
        return UNKNOWN if value is UNKNOWN else not value
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return _compared(node.ops[0], _operand(node.left, known), node.comparators[0], known)
    value = _operand(node, known)
    return UNKNOWN if value is UNKNOWN or isinstance(value, _Name) else bool(value)


def _operand(node: ast.expr, known: _Known) -> object:
    return known.get(node.id, UNKNOWN) if isinstance(node, ast.Name) else _constant(node)


def _compared(op: ast.cmpop, left: object, right: ast.expr, known: _Known) -> object:
    if isinstance(op, (ast.In, ast.NotIn)):
        if not isinstance(right, (ast.Tuple, ast.List, ast.Set)):
            return UNKNOWN
        found = [_same(left, _operand(part, known), known) for part in right.elts]
        same = True if True in found else UNKNOWN if UNKNOWN in found else False
    elif isinstance(op, (ast.Eq, ast.NotEq)):
        same = _same(left, _operand(right, known), known)
    elif isinstance(op, (ast.Is, ast.IsNot)):
        same = _identical(left, _operand(right, known), known)
    else:
        return UNKNOWN
    return UNKNOWN if same is UNKNOWN else same != isinstance(op, (ast.NotIn, ast.NotEq, ast.IsNot))


def _same(left: object, right: object, known: _Known) -> object:
    if left is UNKNOWN or right is UNKNOWN:
        return UNKNOWN
    if isinstance(left, _Name) and isinstance(right, _Name):
        return True if left == right else False if known.differ(left, right) else UNKNOWN
    if isinstance(left, _Name) or isinstance(right, _Name):
        return UNKNOWN  # Mode.FAST may be the very text, or None
    return left == right


def _identical(left: object, right: object, known: _Known) -> object:
    same = _same(left, right, known)
    if same is not True or isinstance(left, _Name):
        return same
    # 1 == True, but it is another object. Of equal numbers and texts
    # only the interpreter knows.
    if any(value is None or isinstance(value, bool) or value is ... for value in (left, right)):
        return left is right
    return UNKNOWN
