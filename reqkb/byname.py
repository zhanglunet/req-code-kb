"""Places that may use a method or property, going by its name alone.

``testlinks`` and ``chain`` list a use only where they can tell which
class an object is of. Python often does not say, as in
``self.channel.members``. Such places are for a person to check, and are
always kept apart from the uses that are certain.
"""

from __future__ import annotations

import ast
import subprocess
from collections.abc import Iterator, Set

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def places(repo: str, commit: str, path: str, qualname: str,
           settled: Set[tuple[str, int]]) -> dict[str, list[int]]:
    """Lines by file that read an attribute of that name, without those
    ``settled``: known to use this definition or another so named. None
    of a definition that is no member of a class."""
    owner, _, name = qualname.rpartition(".")
    # Methods like __init__ are run by syntax, not by their name.
    if not owner or not path.endswith(".py") or name.startswith("__") and name.endswith("__"):
        return {}
    trees = dict(_trees(repo, commit, name))
    if path not in trees or not (bodies := _members(trees[path], owner, name)):
        return {}
    found = {}
    for file, tree in sorted(trees.items()):
        lines = {end for first_line, end in _reads(tree, name, owner if file == path else None)
                 if not {(file, first_line), (file, end)} & settled
                 and not (file == path and any(first <= end <= last for first, last in bodies))}
        if lines:
            found[file] = sorted(lines)
    return found


def _trees(repo: str, commit: str, name: str) -> Iterator[tuple[str, ast.Module]]:
    """The Python files of a commit with that word in them."""
    listed = subprocess.run(
        ["git", "-C", repo, "grep", "-l", "-z", "-w", "-F", "-e", name, commit, "--", "*.py"],
        capture_output=True, check=False).stdout
    paths = [entry.decode("utf-8", "surrogateescape").partition(":")[2]
             for entry in listed.split(b"\0") if entry]
    # A line break would end the request for a file too early.
    paths = [path for path in paths if "\n" not in path]
    if not paths:
        return
    out = subprocess.run(
        ["git", "-C", repo, "cat-file", "--batch"], capture_output=True, check=False,
        input="".join(f"{commit}:{path}\n" for path in paths).encode("utf-8", "surrogateescape")).stdout
    at = 0
    for path in paths:
        end = out.index(b"\n", at)
        size = int(out[at:end].rpartition(b" ")[2])
        source, at = out[end + 1:end + 1 + size], end + size + 2
        try:
            yield path, ast.parse(source)
        except (SyntaxError, ValueError):
            continue


def _members(tree: ast.Module, owner: str, name: str) -> list[tuple[int, int]]:
    """First and last line of the methods of that name in the class."""
    body: list[ast.stmt] = tree.body
    for part in owner.split("."):
        classes = [n for n in ast.walk(ast.Module(body, [])) if isinstance(n, ast.ClassDef) and n.name == part]
        body = [statement for node in classes for statement in node.body]
    return [(n.lineno, n.end_lineno) for n in ast.walk(ast.Module(body, []))
            if isinstance(n, _FUNCTIONS) and n.name == name]


def _reads(tree: ast.Module, name: str, owner: str | None) -> Iterator[tuple[int, int]]:
    """First and last line of each ``x.name`` read, unless ``x`` is a module or the object
    of a class with a member of its own by that name. ``owner`` is the
    class asked about, if it is in this file."""
    modules = {(alias.asname or alias.name).partition(".")[0] for node in ast.walk(tree)
               if isinstance(node, ast.Import) for alias in node.names}
    # (node, class around it, the name of ``self`` if that is another's)
    waiting: list[tuple[ast.AST, str, ast.ClassDef | None, str]] = [(tree, "", None, "")]
    while waiting:
        node, inside, around, other = waiting.pop()
        if isinstance(node, ast.Attribute) and node.attr == name and isinstance(node.ctx, ast.Load) \
                and not (isinstance(node.value, ast.Name) and node.value.id in modules | {other}):
            yield node.lineno, node.end_lineno
        if isinstance(node, ast.ClassDef):
            inside, around = f"{inside}.{node.name}".lstrip("."), node
        elif isinstance(node, _FUNCTIONS) and around is not None:
            first = [*node.args.posonlyargs, *node.args.args][:1]
            own = any(isinstance(n, _FUNCTIONS) and n.name == name for n in around.body)
            other = first[0].arg if first and own and inside != owner else ""
            around = None  # functions within have no self of their own
        waiting += [(child, inside, around, other) for child in ast.iter_child_nodes(node)]
