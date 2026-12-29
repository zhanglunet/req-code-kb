"""Parse repository source into symbols, calls and imports.

Python uses the standard library ``ast`` module. Other languages can
be enabled explicitly with optional Tree-sitter grammars.
This is the "extract symbols" step of the Aider repo-map idea
(extract -> build graph -> PageRank -> cut by budget), reimplemented
here instead of copying ``aider/repomap.py`` so the MVP stays
dependency-free and small.
"""

from __future__ import annotations

import ast
import errno
import hashlib
import os
import stat
from collections.abc import Iterable
from typing import NamedTuple

from .treesitter import EXTENSIONS, SCRIPTS, load_language, parse_code

# Directories that hold caches, build output, tool state or extracted
# archive metadata rather than source worth indexing. A messy folder
# (hundreds of directories, temp files, archive copies) otherwise
# floods the index with junk that crowds real files out of the
# candidate list. Pruned directories are counted and reported by the
# CLI, never dropped silently.
SKIP_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "node_modules",
    ".tox", "build", "dist", ".eggs", "egg-info",
    ".cache", ".idea", ".vscode", ".next", ".nuxt",
    ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "target", "__MACOSX", ".svn", ".hg", "tmp", "temp",
}
MAX_MD_BYTES = 200_000
MAX_CODE_BYTES = 1_000_000
# Exact-duplicate content (extracted archive copies, "file (1).md",
# guide-copy-07.md, ...) is indexed once, under its shallowest path.
# Tiny files are exempt: empty __init__.py files are identical
# everywhere and never crowd the budget, while a copied 160-char
# guide does.
DEDUP_MIN_CHARS = 40
# Valid Python can still nest too deeply for the parser or the visitor
# (generated code with thousands of chained terms). Depending on the
# version and the stage, that surfaces as either of these.
_TOO_COMPLEX_ERRORS = (RecursionError, MemoryError)
# Some older Python releases report NUL bytes as ValueError.
_INVALID_SOURCE_ERRORS = (SyntaxError, ValueError)
_UNRESOLVABLE_PATH_ERRORS = {errno.ENOENT, errno.ELOOP, errno.ENOTDIR}
SOURCE_LANGUAGES = {
    ext: name for name, extensions in EXTENSIONS.items() for ext in extensions
}


def _source_language(path: str) -> str | None:
    if path.endswith(".py"):
        return "python"
    return SOURCE_LANGUAGES.get(os.path.splitext(path)[1])


def _count(skipped: dict[str, int] | None, reason: str) -> None:
    if skipped is not None:
        skipped[reason] = skipped.get(reason, 0) + 1


def iter_source_files(root: str, *, languages: Iterable[str] = (),
                      skipped_languages: dict[str, int] | None = None,
                      skipped: dict[str, int] | None = None,
                      skipped_dirs: dict[str, int] | None = None):
    """Find Python, Markdown and explicitly enabled source formats.

    Files dropped for size or being temp/lock files are counted in
    ``skipped`` by reason; pruned directories are counted by name in
    ``skipped_dirs`` (``.git`` excluded: it is the repo itself).
    """
    enabled = {"python", *languages}
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        kept_dirs = []
        for name in sorted(dirnames):
            if name in SKIP_DIRS:
                if name != ".git":
                    _count(skipped_dirs, name)
            else:
                kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            language = _source_language(name)
            markdown = name.endswith(".md")
            if language in SCRIPTS and os.path.splitext(name)[0].endswith(".min"):
                continue
            if not markdown and language is None:
                continue
            if name.startswith(("~$", ".#")):
                # Office lock files (~$guide.md) and Emacs lock files
                # (.#guide.md) carry a source extension but no content.
                _count(skipped, "temp")
                continue
            disabled = language is not None and language not in enabled
            full = os.path.join(dirpath, name)
            try:
                source_stat = os.stat(full)
            except PermissionError:
                if not disabled:
                    raise
                # An opt-out should not require access to the file target.
                source_stat = None
            except OSError as exc:
                if exc.errno not in _UNRESOLVABLE_PATH_ERRORS:
                    raise
                # Extracted archives can contain unusable file links.
                continue
            if source_stat is not None and not stat.S_ISREG(source_stat.st_mode):
                continue
            if disabled:
                if skipped_languages is not None:
                    skipped_languages[language] = skipped_languages.get(language, 0) + 1
                continue
            if source_stat is not None:
                cap = MAX_MD_BYTES if markdown else MAX_CODE_BYTES
                if source_stat.st_size > cap:
                    _count(skipped, "oversized")
                    continue
            out.append((os.path.relpath(full, root), full))
    return sorted(out)


def _qualname_stack(node: ast.AST) -> list[str]:
    return getattr(node, "_reqkb_stack", [])


class _Visitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.symbols: dict[str, int] = {}   # qualified name -> line number
        self.calls: dict[str, list[tuple[str, int]]] = {}
        self.imports: list[str] = []
        # The three above keep one entry per qualified name and only
        # calls with a readable name. These keep every occurrence, for
        # the atom index (atoms.py).
        # (qualified name, node, whether it sits directly in a class)
        self.definitions: list[tuple[str, ast.AST, bool]] = []
        # (index of the enclosing definition, called name, line number)
        self.call_sites: list[tuple[int | None, str | None, int]] = []
        # (module as written, imported name, line number)
        self.import_sites: list[tuple[str, str | None, int]] = []
        self._stack: list[str] = []
        self._owners: list[int] = []

    def _current(self) -> str:
        return ".".join(self._stack) if self._stack else "<module>"

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._def(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._def(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._def(node)

    def _def(self, node) -> None:
        qualname = ".".join(self._stack + [node.name])
        self.symbols[qualname] = node.lineno
        in_class = bool(self._owners) and isinstance(
            self.definitions[self._owners[-1]][1], ast.ClassDef)
        self._owners.append(len(self.definitions))
        self.definitions.append((qualname, node, in_class))
        self._stack.append(node.name)
        self.generic_visit(node)
        self._stack.pop()
        self._owners.pop()

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.append(alias.name.split(".")[0])
            self.import_sites.append((alias.name, None, node.lineno))
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module:
            self.imports.append(node.module.split(".")[0])
        module = "." * node.level + (node.module or "")
        for alias in node.names:
            self.import_sites.append((module, alias.name, node.lineno))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = None
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        if name:
            self.calls.setdefault(self._current(), []).append((name, node.lineno))
        self.call_sites.append(
            (self._owners[-1] if self._owners else None, name, node.lineno))
        self.generic_visit(node)


def _signature(node) -> str | None:
    try:
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(map(ast.unparse, [*node.bases, *node.keywords]))
            return f"class {node.name}({bases})" if bases else f"class {node.name}"
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
        return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"
    except _TOO_COMPLEX_ERRORS:
        return None


class Definition(NamedTuple):
    """What the words of a definition are taken from (``topic``)."""
    qualname: str
    start_line: int
    end_line: int
    signature: str | None = None
    docstring: str | None = None
    is_class: bool = False


class FileInfo:
    """One indexed file: its symbols, its calls, its raw text."""

    def __init__(self, rel_path: str, text: str) -> None:
        self.path = rel_path
        self.text = text
        self.lines = text.splitlines()
        self.symbols: dict[str, int] = {}
        self.calls: dict[str, list[tuple[str, int]]] = {}
        self.imports: list[str] = []
        self.definitions: list[Definition] = []  # every occurrence
        self.language = _source_language(rel_path)
        self.is_code = self.language is not None
        self._source_ranges: dict[str, tuple[int, int]] = {}
        self.too_complex = False  # indexed as text only, without symbols
        self.undecodable = False  # neither UTF-8 nor GBK; text is partly lost

    @property
    def token_estimate(self) -> int:
        return max(1, len(self.text) // 4)

    def snippet(self, qualname: str, max_lines: int = 60) -> tuple[int, int, str]:
        """Source segment of one symbol: (start line, end line, text).

        Long bodies are truncated to ``max_lines`` with an explicit
        marker: a context fragment shows the shape of a symbol, not
        the whole file. Without the cap, one big class alone (e.g.
        ``CliRunner``) eats a quarter of the token budget.
        """
        if self.language == "python":
            try:
                tree = ast.parse(self.text)
            except (*_INVALID_SOURCE_ERRORS, *_TOO_COMPLEX_ERRORS):
                return 1, 1, ""
            node = self._find(tree.body, qualname.split("."))
            if node is None:
                return 1, 1, ""
            start = node.lineno
            end = getattr(node, "end_lineno", start) or start
        else:
            bounds = self._source_ranges.get(qualname)
            if bounds is None:
                return 1, 1, ""
            start, end = bounds
        if end - start + 1 > max_lines:
            text = "\n".join(self.lines[start - 1:start + max_lines - 1])
            marker = {"javascript": "//", "typescript": "//", "java": "//", "sql": "--"}.get(self.language, "#")
            text += f"\n{marker} ... (truncated to 60 lines)"
            return start, start + max_lines - 1, text
        return start, end, "\n".join(self.lines[start - 1:end])

    @staticmethod
    def _find(body, target):
        if not target:
            return None
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                    and node.name == target[0]:
                if len(target) == 1:
                    return node
                return FileInfo._find(node.body, target[1:])
        return None


def decode_text(raw: bytes) -> tuple[str, bool]:
    """Decode UTF-8, else GBK; the flag is False when neither fits.

    A byte string that merely decodes as GBK proves little: Latin-1,
    Big5 and Shift-JIS text often does too, as wrong characters. Real
    simplified Chinese stays almost entirely within GB2312, whose
    trailing bytes are all 0xA1 or above, so require that.
    """
    try:
        return raw.decode("utf-8-sig"), True
    except UnicodeDecodeError:
        pass
    try:
        text = raw.decode("gbk")
    except UnicodeDecodeError:
        text = ""
    wide = [ch.encode("gbk") for ch in text if ch > "\x7f"]
    if wide and sum(pair[-1] >= 0xA1 for pair in wide) >= 0.9 * len(wide):
        return text, True
    return raw.decode("utf-8", errors="replace"), False


def parse_file(rel_path: str, full_path: str) -> FileInfo | None:
    """Parse one file; return None for binary content.

    A binary renamed to ``.md``/``.py`` (or dropped into an extracted
    archive) would otherwise enter the index as replacement-character
    garbage. NUL bytes in the head are the standard tell.
    """
    with open(full_path, "rb") as fh:
        raw = fh.read()
    if b"\x00" in raw[:8192]:
        return None
    text, decoded = decode_text(raw)
    info = FileInfo(rel_path, text)
    info.undecodable = not decoded
    if info.language is None:
        return info
    if info.language != "python":
        parsed = parse_code(text, info.language, rel_path)
        info._source_ranges = parsed.ranges
        info.symbols = {name: start for name, (start, _) in parsed.ranges.items()}
        info.calls = parsed.calls
        info.imports = parsed.imports
        info.definitions = [
            Definition(name, start, end, table.signature(name)
                       if (table := parsed.tables.get(index)) else None,
                       is_class=node_type in ("class", "interface"))
            for index, (name, node_type, start, end) in enumerate(parsed.definitions)]
        return info
    try:
        visitor = _Visitor()
        visitor.visit(ast.parse(text))
    except _INVALID_SOURCE_ERRORS:
        return info
    except _TOO_COMPLEX_ERRORS:
        info.too_complex = True
        return info
    info.symbols = visitor.symbols
    info.calls = visitor.calls
    info.imports = visitor.imports
    info.definitions = [Definition(
        qualname, min([node.lineno, *(d.lineno for d in node.decorator_list)]),
        node.end_lineno, _signature(node), ast.get_docstring(node, clean=False),
        isinstance(node, ast.ClassDef)) for qualname, node, _ in visitor.definitions]
    return info


def _path_rank(rel_path: str) -> tuple[int, int, str]:
    """Prefer the shallowest, then shortest, path for duplicate content."""
    return (rel_path.count("/"), len(rel_path), rel_path)


def parse_repo(root: str, *, languages: Iterable[str] = (),
               skipped_languages: dict[str, int] | None = None,
               skipped: dict[str, int] | None = None,
               skipped_dirs: dict[str, int] | None = None) -> dict[str, FileInfo]:
    """Parse the selected source files under root, indexed by relative path.

    Binary files and exact-duplicate content are dropped and counted
    in ``skipped`` (``binary`` / ``duplicate``); see
    :func:`iter_source_files` for the other reasons.
    """
    languages = tuple(languages)
    for name in languages:
        load_language(name)
    files: dict[str, FileInfo] = {}
    kept_by_digest: dict[str, str] = {}
    for rel, full in iter_source_files(root, languages=languages,
                                       skipped_languages=skipped_languages,
                                       skipped=skipped,
                                       skipped_dirs=skipped_dirs):
        try:
            info = parse_file(rel, full)
        except OSError as exc:
            # A scanned file or link target can change before opening it.
            if exc.filename != full or exc.errno not in _UNRESOLVABLE_PATH_ERRORS:
                raise
            continue
        if info is None:
            _count(skipped, "binary")
            continue
        if len(info.text) >= DEDUP_MIN_CHARS:
            digest = hashlib.sha256(info.text.encode("utf-8")).hexdigest()
            kept = kept_by_digest.get(digest)
            if kept is not None:
                _count(skipped, "duplicate")
                if _path_rank(rel) >= _path_rank(kept):
                    continue
                # The copy seen first was deeper (archive/docs/x.md
                # sorts before docs/x.md); keep the original instead.
                del files[kept]
                kept_by_digest[digest] = rel
            else:
                kept_by_digest[digest] = rel
        files[rel] = info
    return files
