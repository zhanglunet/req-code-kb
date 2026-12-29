"""Atom index: what one commit of a repository contains, with sources.

A snapshot lists every file of the commit with what became of it, and
the atoms found in the readable ones: implementations (functions,
classes, methods, script entry points), interfaces (click commands,
environment variables, SQL tables), documentation sections and test
cases. Each atom points at a path and line range of that commit. What
could not be read or worked out is recorded as such, never left out
silently (docs/atom-index.md).

Content comes from the commit itself, not from the working tree, so a
location is valid for the commit even with uncommitted edits around.
One database file holds one snapshot; a rebuild replaces it in a single
transaction, so readers see either the old snapshot or the new one.
Files that did not change since are not read again (``records``).
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import platform
import re
import sqlite3
import subprocess
import warnings
import zlib
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from . import __version__
from .interfaces import find_interfaces
from .javalinks import link_java
from .javaread import JavaModule, is_setting, read_java
from .names import Names
from .parse import (
    _INVALID_SOURCE_ERRORS,
    _TOO_COMPLEX_ERRORS,
    DEDUP_MIN_CHARS,
    MAX_CODE_BYTES,
    MAX_MD_BYTES,
    SKIP_DIRS,
    _path_rank,
    _signature,
    _source_language,
    _Visitor,
    decode_text,
)
from .records import Atom, FileRecord, dump, load, parser_versions, readers
from .retrieve import split_markdown_sections
from .templates import is_template
from .testlinks import Command, collect, is_overload, link_uses
from .treesitter import MODULE, SCRIPTS, load_language, parse_code
from .tsproject import CONFIG_RE, Places, TsProject, link_modules, read_config
from .tsread import TsModule, read_module
from .words import FileWords, is_test_path, pack, unpack

FORMAT_VERSION = 17
LOCK_TIMEOUT = 5.0  # seconds to wait for another reqkb process
TURN_TIMEOUT = 600.0  # the same where that one analyses a whole repository
_APPLICATION_ID = 0x72716B62  # "rqkb": marks the file as ours to replace

IMPLEMENTATION, INTERFACE = "implementation", "interface"
DOCUMENT, TEST = "document", "test"
KINDS = (IMPLEMENTATION, INTERFACE, DOCUMENT, TEST)
# Told to every reader of a snapshot, so that finding none of these is
# not mistaken for the repository having none.
PARTIAL_KINDS = {
    INTERFACE: "只收录 click 命令、环境变量、SQL 表和视图",
    TEST: "只识别 Python 测试",
}
# Imports hinting at interfaces that are not collected.
_OTHER_FRAMEWORKS = (
    "aiohttp", "argparse", "celery", "django", "fastapi", "flask", "optparse",
    "pydantic", "pydantic_settings", "sqlalchemy", "starlette", "tornado", "typer")
STATUSES = ("ok", "error", "ignored", "unsupported")

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files (
    path TEXT PRIMARY KEY, blob TEXT NOT NULL, size INTEGER,
    language TEXT, status TEXT NOT NULL, reason TEXT, detail TEXT,
    content BLOB);
CREATE TABLE atoms (
    n INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL, type TEXT NOT NULL, language TEXT NOT NULL,
    name TEXT NOT NULL, qualname TEXT NOT NULL, signature TEXT,
    path TEXT NOT NULL REFERENCES files(path),
    start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
    details TEXT NOT NULL, implementation INTEGER REFERENCES atoms(n),
    missing TEXT NOT NULL, words INTEGER);
CREATE TABLE words (word TEXT PRIMARY KEY, entries BLOB NOT NULL) WITHOUT ROWID;
CREATE INDEX atoms_by_name ON atoms(name, language, path);
CREATE TABLE calls (
    caller INTEGER REFERENCES atoms(n), path TEXT NOT NULL REFERENCES files(path),
    line INTEGER NOT NULL, name TEXT, scope TEXT, candidates INTEGER NOT NULL,
    linked INTEGER NOT NULL);
CREATE INDEX calls_by_caller ON calls(caller);
CREATE TABLE links (
    source INTEGER NOT NULL REFERENCES atoms(n), target INTEGER NOT NULL REFERENCES atoms(n),
    line INTEGER NOT NULL, via TEXT NOT NULL, candidates INTEGER NOT NULL,
    PRIMARY KEY (source, target)) WITHOUT ROWID;
CREATE INDEX atoms_by_path ON atoms(path);
CREATE INDEX atoms_by_implementation ON atoms(implementation);
CREATE INDEX links_by_target ON links(target);
CREATE TABLE reports (
    n INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    root TEXT NOT NULL, runtime TEXT, imported_at TEXT NOT NULL);
CREATE TABLE results (
    report INTEGER NOT NULL REFERENCES reports(n), test INTEGER REFERENCES atoms(n),
    name TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT);
CREATE INDEX results_by_test ON results(test);
CREATE TABLE imports (
    path TEXT NOT NULL REFERENCES files(path), line INTEGER NOT NULL,
    module TEXT NOT NULL, name TEXT);
CREATE TABLE script_imports (
    path TEXT NOT NULL REFERENCES files(path), target TEXT NOT NULL REFERENCES files(path),
    name TEXT NOT NULL, only_types INTEGER NOT NULL, loads INTEGER NOT NULL);
CREATE TABLE kept (path TEXT PRIMARY KEY REFERENCES files(path), result BLOB NOT NULL);
"""
# Atom types a call can lead to; a script entry point has no callable name.
_NOT_CALLABLE = ("script", "section", "preamble", "statement")


class SnapshotError(RuntimeError):
    """The snapshot could not be built or read; the message is for the user."""


# --- reading a commit -------------------------------------------------

def _git(repo: str, *args: str) -> bytes:
    try:
        return subprocess.run(["git", "-C", repo, *args], check=True,
                              capture_output=True).stdout
    except FileNotFoundError as exc:
        raise SnapshotError("找不到 git 命令，无法读取提交。") from exc
    except subprocess.CalledProcessError as exc:
        reason = exc.stderr.decode("utf-8", "replace").strip()
        raise SnapshotError(f"git {args[0]} 失败：{reason}") from exc


def _resolve_commit(repo: str, commit: str) -> str:
    _git(repo, "rev-parse", "--git-dir")
    try:
        if commit.startswith("-"):
            raise SnapshotError(commit)
        return _git(repo, "rev-parse", "--verify", "--quiet",
                    f"{commit}^{{commit}}").decode().strip()
    except SnapshotError:
        raise SnapshotError(f"仓库里找不到提交 {commit}。") from None


def _list_files(repo: str, commit: str) -> Iterator[tuple[str, FileRecord]]:
    """(git mode, record) for every entry of the commit below ``repo``."""
    out = _git(repo, "ls-tree", "-r", "-l", "-z", "--full-name", commit)
    for entry in filter(None, out.split(b"\0")):
        head, raw_path = entry.split(b"\t", 1)
        mode, _type, blob, size = head.decode().split()
        yield mode, FileRecord(raw_path.decode("utf-8", "backslashreplace"), blob,
                               None if size == "-" else int(size))


class _Blobs:
    """Reads file contents through one ``git cat-file`` process."""

    def __init__(self, repo: str) -> None:
        self._process = subprocess.Popen(
            ["git", "-C", repo, "cat-file", "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def read(self, blob: str) -> bytes:
        self._process.stdin.write(blob.encode() + b"\n")
        self._process.stdin.flush()
        header = self._process.stdout.readline().split()
        if len(header) != 3:
            raise SnapshotError(f"仓库缺少文件内容 {blob}，可能是不完整的克隆。")
        size = int(header[2])
        data = self._process.stdout.read(size + 1)
        if len(data) != size + 1:
            raise SnapshotError(f"读取文件内容 {blob} 时 git 中断。")
        return data[:-1]

    def close(self) -> None:
        self._process.stdin.close()
        self._process.stdout.close()
        self._process.wait()


# --- finding atoms ----------------------------------------------------

def _screen(mode: str, record: FileRecord, languages: set[str]) -> None:
    """Apply the rules that need no content (same ones as ``build``)."""
    *directories, name = record.path.split("/")
    record.language = "markdown" if name.endswith(".md") else _source_language(name)
    skipped = next((part for part in directories if part in SKIP_DIRS), None)
    if mode == "160000":
        record.mark("ignored", "submodule")
    elif mode == "120000":
        record.mark("ignored", "symlink")
    elif skipped:
        record.mark("ignored", "directory", skipped)
    elif record.language is None:
        record.mark("unsupported", "file-type", os.path.splitext(name)[1] or None)
    elif record.language in SCRIPTS and os.path.splitext(name)[0].endswith(".min"):
        record.mark("ignored", "minified")
    elif name.startswith(("~$", ".#")):
        record.mark("ignored", "temp")
    elif record.language not in languages:
        record.mark("unsupported", "language-disabled", record.language)
    elif record.size > (MAX_MD_BYTES if record.language == "markdown" else MAX_CODE_BYTES):
        record.mark("ignored", "oversized")


def _is_main_guard(node: ast.AST) -> bool:
    if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)):
        return False
    sides = [node.test.left, node.test.comparators[0]]
    return any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides) and any(
        isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)


def _is_test(path: str, qualname: str, classes: dict[str, ast.ClassDef]) -> bool:
    """Whether pytest or unittest would collect it, judged by name.

    A class counts when it is named ``Test*`` or inherits from
    something in a test file, or from a ``*TestCase`` anywhere.
    """
    scope, _, name = qualname.rpartition(".")
    if not name.startswith("test"):
        return False
    file_name = path.rsplit("/", 1)[-1]
    test_file = file_name.startswith("test_") or file_name.endswith("_test.py")
    if not scope:
        return test_file
    if scope not in classes:
        return False  # nested in a function: a helper, never collected
    bases = [ast.unparse(base) for base in classes[scope].bases]
    return any(base.endswith("TestCase") for base in bases) or test_file and (
        classes[scope].name.startswith("Test") or any(base != "object" for base in bases))


def _python_atoms(record: FileRecord, text: str) -> None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the indexed code's, not ours
            tree = ast.parse(text)
        visitor = _Visitor()
        visitor.visit(tree)
    except _INVALID_SOURCE_ERRORS as exc:
        line = getattr(exc, "lineno", None)
        record.mark("error", "syntax-error",
                    f"第 {line} 行：{exc.msg}" if line else str(exc))
        return
    except _TOO_COMPLEX_ERRORS:
        record.mark("error", "too-complex")
        return
    tests = []
    classes = {name: node for name, node, _ in visitor.definitions
               if isinstance(node, ast.ClassDef)}
    for qualname, node, in_class in visitor.definitions:
        is_class = isinstance(node, ast.ClassDef)
        test = not is_class and _is_test(record.path, qualname, classes)
        signature = _signature(node)
        missing = [] if signature else ["signature"]
        if test:
            missing += ["target", "runtime", "result"]
            tests.append(len(record.atoms))
        record.atoms.append(Atom(
            TEST if test else IMPLEMENTATION,
            "class" if is_class else "method" if in_class else "function",
            node.name, qualname,
            min([node.lineno, *(d.lineno for d in node.decorator_list)]),
            node.end_lineno, signature, missing))
    record.calls = visitor.call_sites
    record.imports = visitor.import_sites

    if record.path.rsplit("/", 1)[-1] == "__main__.py":
        entries = [(1, len(_lines(text)), tree)] if tree.body else []
    else:
        entries = [(n.lineno, n.end_lineno, n) for n in tree.body if _is_main_guard(n)]
    scripts = []
    for start, end, node in entries:
        index = _add_script(record, "__main__", start, end)
        record.calls = [
            (index if owner is None and start <= line <= end else owner, name, line)
            for owner, name, line in record.calls]
        scripts.append((index, start, end, node))
    names = Names(tree)
    for index, (_, node, _) in enumerate(visitor.definitions):
        if is_overload(node, names):
            record.atoms[index].details["overload"] = True
    commands = []
    for item in find_interfaces(visitor.definitions, names):
        owner = item.owner
        if owner is None:
            owner = next((index for index, start, end, _ in scripts
                          if start <= item.start_line <= end), None)
        if item.type in ("command", "group"):
            commands.append(Command(item.owner, len(record.atoms), item.name,
                                    item.details["parameters"], item.parent))
        record.atoms.append(Atom(
            INTERFACE, item.type, item.name, item.name, item.start_line, item.end_line,
            item.signature, item.missing + ([] if owner is not None else ["implementation"]),
            item.details, owner))
    _weigh(record, text, {
        index: ast.get_docstring(node, clean=False)
        for index, (_, node, _) in enumerate(visitor.definitions)})
    record.module = collect(visitor.definitions, names, tests, commands,
                            [(index, node) for index, _, _, node in scripts])


def _weigh(record: FileRecord, text: str, docstrings: dict[int, str | None]) -> None:
    """Note the words of what can be found by intent: definitions and
    tables, other than those of tests."""
    if is_test_path(record.path):
        return
    file_words = FileWords(record.path, _lines(text))
    commands: dict[int, list[str]] = {}
    for atom in record.atoms:
        if atom.type in ("command", "group") and atom.implementation is not None:
            commands.setdefault(atom.implementation, []).append(atom.name)
    for index, atom in enumerate(record.atoms):
        if atom.details.get("overload") or atom.type in _NOT_CALLABLE \
                or atom.kind != IMPLEMENTATION and atom.type not in ("table", "view"):
            continue
        atom.words = file_words.weigh(
            [atom.qualname, *commands.get(index, ())], atom.signature, docstrings.get(index),
            None if atom.type == "class" else (atom.start_line, atom.end_line))


def _add_script(record: FileRecord, name: str, start: int, end: int) -> int:
    record.atoms.append(Atom(IMPLEMENTATION, "script", name, name, start, end,
                             missing=["signature"]))
    return len(record.atoms) - 1


def _tree_sitter_atoms(record: FileRecord, text: str) -> None:
    parsed = parse_code(text, record.language, record.path)
    is_script = record.language in SCRIPTS
    if is_script:
        try:
            record.module = read_module(parsed)
        except RecursionError:
            record.mark("error", "too-complex")
    elif record.language == "java":
        try:
            record.module = read_java(parsed.root, parsed.defined)
        except RecursionError:
            record.mark("error", "too-complex")
    if parsed.has_error and record.status == "ok":
        record.mark("error", "partial-parse")
    for index, (qualname, node_type, start, end) in enumerate(parsed.definitions):
        name = qualname.split(".")[-1]
        if table := parsed.tables.get(index):
            record.atoms.append(Atom(
                INTERFACE, table.type, name, qualname, start, end,
                table.signature(qualname),
                ["tests", "implementation"] + ([] if table.complete else ["columns"]),
                {"columns": table.columns, "constraints": table.constraints}))
            continue
        if record.language == "sql":
            type_ = "statement" if re.fullmatch(r"statement_\d+_\d+", name) else "object"
        else:
            type_ = node_type if is_script or record.language == "java" else "function"
        record.atoms.append(Atom(IMPLEMENTATION, type_, name, qualname, start, end,
                                 missing=["signature"]))
    record.calls = parsed.call_sites
    record.imports = parsed.import_sites
    if MODULE in parsed.ranges or is_script and record.module and any(
            unit["owner"] is None and unit["uses"] for unit in record.module.units):
        index = _add_script(record, MODULE, *parsed.ranges.get(MODULE, (1, len(_lines(text)))))
        record.calls = [(index if owner is None else owner, name, line)
                        for owner, name, line in record.calls]
    _weigh(record, text, {})


def _lines(text: str) -> list[str]:
    """Lines as git and editors count them; ``splitlines`` also breaks
    at form feeds and Unicode separators."""
    lines = re.split(r"\r\n|\r|\n", text)
    return lines if lines[-1] else lines[:-1]


def _text(content: bytes) -> str:
    return zlib.decompress(content).decode("utf-8", "surrogatepass")


def _document_atoms(record: FileRecord, text: str) -> None:
    lines = _lines(text)
    sections = split_markdown_sections(lines)
    missing = ["evidence_status", "implementations"]
    # Text before the first h2, or the whole file when it has none.
    end = sections[0]["start_line"] - 1 if sections else len(lines)
    if any(line.strip() for line in lines[:end]):
        title = next((m.group(1) for line in lines[:end]
                      if (m := re.match(r"#\s+(.*?)\s*#*\s*$", line))), "") \
            or record.path.rsplit("/", 1)[-1]
        record.atoms.append(Atom(DOCUMENT, "preamble", title, title, 1, end,
                                 missing=missing))
    for section in sections:
        record.atoms.append(Atom(
            DOCUMENT, "section", section["heading"], section["title_path"],
            section["start_line"], section["end_line"], missing=missing))


def _is_copy(record: FileRecord, originals: dict[str, str]) -> bool:
    if record.digest is None:
        return False
    original = originals.setdefault(record.digest, record.path)
    if original == record.path:
        return False
    record.mark("ignored", "duplicate", original)
    return True


def _read_atoms(record: FileRecord, raw: bytes, originals: dict[str, str]) -> None:
    if b"\x00" in raw[:8192]:
        record.mark("ignored", "binary")
        return
    text, decoded = decode_text(raw)
    if len(text) >= DEDUP_MIN_CHARS:
        record.digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if _is_copy(record, originals):
            return
    record.content = zlib.compress(text.encode("utf-8", "surrogatepass"))
    if record.language == "markdown":
        _document_atoms(record, text)
    elif record.language == "python":
        _python_atoms(record, text)
    else:
        _tree_sitter_atoms(record, text)
    if not decoded and record.status == "ok":
        record.mark("error", "undecodable")
    if record.reason != "too-complex":  # may fit another time
        record.kept = dump(record)


def _reuse(record: FileRecord, content: bytes, kept: bytes, originals: dict[str, str]) -> None:
    load(record, kept)
    if _is_copy(record, originals):
        record.atoms, record.calls, record.imports, record.module = [], [], [], None
        record.kept = None
    else:
        record.content = content


def scan_commit(repo: str, commit: str, languages: Iterable[str] = (),
                previous: dict[tuple[str, str], tuple[bytes, bytes]] | None = None,
                configs: dict[str, dict] | None = None,
                ) -> tuple[list[FileRecord], dict[str, int]]:
    """Every file of the commit, with its atoms or the reason it has none;
    then how many were ``read``, and ``reused`` from ``_previous``.
    ``configs`` takes in what says where modules are."""
    enabled = {"python", "markdown", *languages}
    records = []
    for mode, record in _list_files(repo, commit):
        _screen(mode, record, enabled)
        records.append(record)
    originals: dict[str, str] = {}
    counts = {"read": 0, "reused": 0}
    with closing(_Blobs(repo)) as blobs:
        # Best path first, so that of identical files that one is kept.
        for record in sorted(records, key=lambda r: _path_rank(r.path)):
            if record.status != "ok":
                continue
            if found := (previous or {}).get((record.path, record.blob)):
                _reuse(record, *found, originals)
                counts["reused"] += 1
            else:
                _read_atoms(record, blobs.read(record.blob), originals)
                counts["read"] += 1
        for record in records:  # for the call chains, as what a page of Django reads
            if record.reason == "file-type" and is_template(record.path) and record.size <= MAX_MD_BYTES:
                text = decode_text(blobs.read(record.blob))[0]
                record.content = zlib.compress(text.encode("utf-8", "surrogatepass"))
        if "java" in enabled:
            for record in records:
                if record.reason == "file-type" and is_setting(record.path) and record.size <= MAX_CODE_BYTES:
                    text = decode_text(blobs.read(record.blob))[0]
                    if not record.path.endswith(".xml") or "<mapper" in text:
                        record.content = zlib.compress(text.encode("utf-8", "surrogatepass"))
        if configs is not None:
            _read_configs({r.path: r for r in records if r.reason == "file-type"
                           and r.size <= MAX_MD_BYTES}, blobs, configs)
    return sorted(records, key=lambda r: r.path), counts


def _is_page(path: str, text: str) -> bool:
    """False for HTML that is no page of a front end, but maybe one of
    many of a manual."""
    return not path.endswith((".html", ".htm")) or bool(re.search(r"<script\b[^>]*\bsrc\b", text, re.I))


def _read_configs(records: dict[str, FileRecord], blobs: _Blobs, configs: dict[str, dict]) -> None:
    """Takes in the settings of packages and compilers, and those they
    extend, which may have any name."""
    waiting = [path for path in records if CONFIG_RE.search(path)]
    while waiting:
        for path in waiting:
            text = decode_text(blobs.read(records[path].blob))[0]
            if not _is_page(path, text):
                continue
            configs[path] = read_config(text)
            # For the call chains, which look at it again.
            records[path].content = zlib.compress(text.encode("utf-8", "surrogatepass"))
        known = Places(set(), configs)
        waiting = sorted({p for path in waiting if path in configs for places in known.above(path)
                          if (p := next((p for p in places if p in records), None))} - configs.keys())


# --- storing ----------------------------------------------------------

def _is_locked(exc: sqlite3.Error) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc)


def _locked(db_path: str) -> SnapshotError:
    return SnapshotError(f"{db_path} 正被另一个 reqkb 读取或重建，请稍后重试。")


@contextmanager
def one_at_a_time(db_path: str) -> Iterator[None]:
    """Waits for whoever else is rebuilding and reading the index in one
    go: SQLite alone would give up on a long read. The lock is on a file
    of its own beside it, and ends with the process holding it."""
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    lock = sqlite3.connect(db_path + ".lock", timeout=TURN_TIMEOUT, isolation_level=None)
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if _is_locked(exc):
                raise _locked(db_path) from exc
            raise SnapshotError(f"写不了 {db_path}.lock：{exc}") from exc
        yield
    finally:
        lock.close()


def _connect(db_path: str) -> sqlite3.Connection:
    """Open for writing; refuse a file that is not an atom index."""
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    connection = sqlite3.connect(db_path, timeout=LOCK_TIMEOUT, isolation_level=None)
    try:
        ours = connection.execute("PRAGMA application_id").fetchone()[0] == _APPLICATION_ID
        used = connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        connection.close()
        if _is_locked(exc):
            raise _locked(db_path) from exc
        raise SnapshotError(f"{db_path} 不是原子索引文件，未改动。") from exc
    if used and not ours:
        connection.close()
        raise SnapshotError(f"{db_path} 是别的数据库，未改动。")
    return connection


def _atom_id(kind: str, path: str, qualname: str, occurrence: int) -> str:
    """``kind:path::qualname``, then ``@2`` and so on for repeated names.

    Headings and file names can hold these separators themselves, so
    they are percent-encoded where they would make two ids collide.
    """
    path = path.replace("%", "%25").replace(":", "%3A")
    qualname = qualname.replace("%", "%25").replace("@", "%40")
    suffix = f"@{occurrence}" if occurrence > 1 else ""
    return f"{kind}:{path}::{qualname}{suffix}"


def _previous(connection: sqlite3.Connection, current: dict[str, str],
              ) -> dict[tuple[str, str], tuple[bytes, bytes]]:
    """(path, blob) -> (content, kept result) of the files the index holds
    that the ``current`` readers would read the same way."""
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
        return {}
    info = {key: json.loads(value) for key, value in connection.execute("SELECT * FROM meta")}
    if info.get("format") != FORMAT_VERSION:
        return {}
    same = [name for name, reader in info["readers"].items() if current.get(name) == reader]
    return {(path, blob): (content, result) for path, blob, content, result in connection.execute(
        "SELECT path, blob, content, result FROM files JOIN kept USING (path) "
        f"WHERE language IN ({', '.join('?' * len(same))})", same)}


def _write(connection: sqlite3.Connection, info: dict, records: list[FileRecord],
           configs: dict[str, dict]) -> None:
    for table in ("kept", "words", "results", "reports", "links", "calls", "imports",
                  "script_imports", "atoms", "files", "meta"):
        connection.execute(f"DROP TABLE IF EXISTS {table}")
    for statement in _SCHEMA.split(";\n"):
        if statement.strip():
            connection.execute(statement)
    connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
    connection.executemany("INSERT INTO meta VALUES (?, ?)", [
        (key, json.dumps(value, ensure_ascii=False)) for key, value in info.items()])
    connection.executemany("INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
        (r.path, r.blob, r.size, r.language, r.status, r.reason, r.detail, r.content)
        for r in records])
    connection.executemany("INSERT INTO kept VALUES (?, ?)", [
        (r.path, r.kept) for r in records if r.kept is not None])

    by_path = {record.path: record for record in records}
    links, explained = link_uses(
        {r.path: r.module for r in records if r.module and r.language == "python"},
        {r.path: r.detail for r in records
         if r.reason == "duplicate" and r.language == "python"})
    project = TsProject(
        {r.path: r.module for r in records if isinstance(r.module, TsModule)}, configs,
        {r.path: r.detail for r in records if r.reason == "duplicate" and r.language in SCRIPTS})
    script_links, script_explained = link_modules(project, {
        r.path: len(r.atoms) - 1 for r in records if isinstance(r.module, TsModule)
        and r.atoms and r.atoms[-1].name == MODULE})
    java_links, java_explained = link_java({r.path: r.module for r in records if isinstance(r.module, JavaModule)})
    links |= script_links | java_links
    explained += script_explained
    explained += java_explained
    for (path, index), found in links.items():
        if by_path[path].atoms[index].kind != TEST:
            continue
        if found:
            by_path[path].atoms[index].missing.remove("target")
        for link in found:
            missing = by_path[link.target[0]].atoms[link.target[1]].missing
            if "tests" in missing:
                missing.remove("tests")

    in_file: dict[tuple[str, str], int] = {}
    in_repo: dict[tuple[str, str], int] = {}
    numbers: dict[tuple[str, int], int] = {}
    atom_rows = []
    words: dict[str, list[tuple[int, int]]] = {}
    for record in records:
        seen: dict[tuple[str, str], int] = {}
        for index, atom in enumerate(record.atoms):
            # Same-named atoms of a file are numbered in source order.
            named = (atom.kind, atom.qualname)
            seen[named] = seen.get(named, 0) + 1
            atom_id = _atom_id(atom.kind, record.path, atom.qualname, seen[named])
            number = numbers[record.path, index] = len(atom_rows) + 1
            atom_rows.append((
                number, atom_id, atom.kind, atom.type, record.language, atom.name,
                atom.qualname, atom.signature, record.path, atom.start_line,
                atom.end_line, json.dumps(atom.details, ensure_ascii=False),
                None if atom.implementation is None
                else numbers[record.path, atom.implementation],
                json.dumps(atom.missing), atom.words.total() if atom.words else None))
            for word, weight in (atom.words or {}).items():
                words.setdefault(word, []).append((number, weight))
            if atom.kind != INTERFACE and atom.type not in _NOT_CALLABLE:
                for table, key in ((in_file, (record.path, atom.name)),
                                   (in_repo, (record.language, atom.name))):
                    table[key] = table.get(key, 0) + 1
    connection.executemany(
        f"INSERT INTO atoms VALUES ({', '.join('?' * 15)})", atom_rows)
    connection.executemany("INSERT INTO words VALUES (?, ?)", [
        (word, pack(entries)) for word, entries in sorted(words.items())])

    connection.executemany("INSERT INTO links VALUES (?, ?, ?, ?, ?)", [
        (numbers[source], numbers[link.target], link.line, link.via, link.candidates)
        for source, found in links.items() for link in found])

    def call_rows():
        for record in records:
            for owner, name, line in record.calls:
                scope, count = None, 0
                if (record.path, name) in in_file:
                    scope, count = "file", in_file[record.path, name]
                elif (record.language, name) in in_repo:
                    scope, count = "repo", in_repo[record.language, name]
                linked = explained[record.path, owner, line, name] > 0
                explained[record.path, owner, line, name] -= linked
                yield (numbers.get((record.path, owner)), record.path, line,
                       name, scope, count, linked)

    connection.executemany("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?, ?)", call_rows())
    connection.executemany("INSERT INTO imports VALUES (?, ?, ?, ?)", [
        (r.path, line, module, name) for r in records for module, name, line in r.imports])
    connection.executemany("INSERT INTO script_imports VALUES (?, ?, ?, ?, ?)",
                           sorted(set(project.imports())))
    connection.execute("INSERT INTO meta VALUES ('run', ?)", (json.dumps(sorted(project.places.run())),))


def build_snapshot(repo: str, db_path: str, *, commit: str = "HEAD",
                   languages: Iterable[str] = (), repo_name: str = "",
                   reuse: bool = True) -> dict[str, int]:
    """Index one commit into ``db_path``, replacing what it held.

    Files the index already holds unchanged are not read again, unless
    ``reuse`` is off; the outcome is the same. Returns how many files
    were ``read`` and ``reused``.
    """
    languages = sorted(set(languages))
    for name in languages:
        load_language(name)
    sha = _resolve_commit(repo, commit)
    root = _git(repo, "rev-parse", "--show-prefix").decode("utf-8", "replace").strip()
    connection = _connect(db_path)
    try:
        current = readers(languages)
        records, counts = scan_commit(
            repo, sha, languages, _previous(connection, current) if reuse else None,
            configs := {} if {*SCRIPTS} & {*languages} else None)
        info = {
            "format": FORMAT_VERSION,
            "repo": repo_name,
            "commit": sha,
            "root": root or ".",
            "languages": ["markdown", "python", *languages],
            "parsers": {"reqkb": __version__, "python-ast": platform.python_version(),
                        **parser_versions(languages)},
            "readers": current,
            "partial_kinds": PARTIAL_KINDS,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        connection.execute("BEGIN IMMEDIATE")
        _write(connection, info, records, configs or {})
        connection.execute("COMMIT")
        return counts
    except sqlite3.OperationalError as exc:
        if _is_locked(exc):
            raise _locked(db_path) from exc
        raise
    finally:
        connection.close()  # rolls back whatever was not committed


# --- reading ----------------------------------------------------------

class Snapshot:
    """Read access to one snapshot; use as a context manager.

    One read transaction spans its lifetime, so everything it returns
    belongs to the commit in ``info``. A rebuild has to wait until it
    is closed.
    """

    def __init__(self, db_path: str) -> None:
        if not os.path.isfile(db_path):
            raise SnapshotError(f"找不到原子索引 {db_path}，请先运行 reqkb snapshot。")
        self._db = sqlite3.connect(db_path, timeout=LOCK_TIMEOUT, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("BEGIN")
            self.info = {row["key"]: json.loads(row["value"])
                         for row in self._db.execute("SELECT key, value FROM meta")}
        except sqlite3.DatabaseError as exc:
            self._db.close()
            if _is_locked(exc):
                raise _locked(db_path) from exc
            raise SnapshotError(f"{db_path} 不是原子索引文件。") from exc
        if self.info.get("format") != FORMAT_VERSION:
            self._db.close()
            raise SnapshotError(f"{db_path} 的格式版本不同，请重新运行 reqkb snapshot。")

    def __enter__(self) -> "Snapshot":
        return self

    def __exit__(self, *_exc) -> None:
        self._db.close()

    def _rows(self, sql: str, args: tuple | dict = ()) -> list[dict]:
        return [dict(row) for row in self._db.execute(sql, args)]

    def file_counts(self) -> dict[str, int]:
        """Files by status; ``scanned`` is their sum."""
        counts = dict.fromkeys(("scanned", *STATUSES), 0)
        for row in self._db.execute("SELECT status, count(*) FROM files GROUP BY status"):
            counts[row[0]] = row[1]
            counts["scanned"] += row[1]
        return counts

    def reasons(self) -> list[dict]:
        """Files not fully read, by status, reason and count."""
        return self._rows("""
            SELECT status, reason, count(*) AS count FROM files
            WHERE status != 'ok' GROUP BY status, reason
            ORDER BY status, count DESC, reason""")

    def files(self, status: str) -> list[dict]:
        return self._rows(
            "SELECT path, blob, size, language, status, reason, detail FROM files "
            "WHERE status = ? ORDER BY path", (status,))

    def atom_counts(self) -> dict[str, int]:
        """Atoms by kind; ``info["partial_kinds"]`` tells which are partial."""
        counts = dict.fromkeys(KINDS, 0)
        counts.update(self._db.execute(
            "SELECT kind, count(*) FROM atoms GROUP BY kind").fetchall())
        return counts

    def other_frameworks(self) -> dict[str, int]:
        """Files importing packages whose interfaces are not collected."""
        counts: dict[str, set[str]] = {}
        for module, path in self._db.execute("SELECT DISTINCT module, path FROM imports"):
            if (top := module.split(".")[0]) in _OTHER_FRAMEWORKS:
                counts.setdefault(top, set()).add(path)
        return {name: len(counts[name]) for name in sorted(counts)}

    def call_counts(self) -> dict[str, int]:
        """Calls by how many definitions share the called name."""
        row = self._db.execute("""
            SELECT count(*), coalesce(sum(candidates = 1), 0),
                   coalesce(sum(candidates > 1), 0),
                   coalesce(sum(candidates = 0 AND name IS NOT NULL), 0),
                   coalesce(sum(name IS NULL), 0) FROM calls""").fetchone()
        return dict(zip(("total", "one", "several", "none", "dynamic"), row))

    @staticmethod
    def _atom(row: dict) -> dict:
        row.pop("n")
        row.pop("words")
        row["implementation"] = row.pop("implementation_id")
        return row | {"missing": json.loads(row["missing"]),
                      "details": json.loads(row["details"])}

    def find(self, query: str, *, kind: str | None = None, limit: int = 20) -> list[dict]:
        """Atoms whose qualified name or path contains ``query``, exact names first."""
        pattern = "%" + re.sub(r"([\\%_])", r"\\\1", query) + "%"
        return [self._atom(row) for row in self._rows(r"""
            SELECT *, (SELECT i.id FROM atoms i WHERE i.n = atoms.implementation)
                AS implementation_id FROM atoms
            WHERE (qualname LIKE :pattern ESCAPE '\' OR path LIKE :pattern ESCAPE '\')
              AND (:kind IS NULL OR kind = :kind)
            ORDER BY qualname != :query AND name != :query,
                     qualname NOT LIKE :pattern ESCAPE '\', path, start_line, n
            LIMIT :limit""", {"pattern": pattern, "kind": kind, "query": query,
                              "limit": limit})]

    def _atoms(self, where: str, args: tuple, order: str = "path, start_line, n") -> list[dict]:
        return [self._atom(row) for row in self._rows(f"""
            SELECT *, (SELECT i.id FROM atoms i WHERE i.n = atoms.implementation)
                AS implementation_id FROM atoms WHERE {where} ORDER BY {order}""", args)]

    def atom(self, atom_id: str) -> dict | None:
        return next(iter(self._atoms("id = ?", (atom_id,))), None)

    def named(self, name: str) -> list[dict]:
        """Atoms with exactly this name or qualified name."""
        return self._atoms("name = ? OR qualname = ?", (name, name))

    def searchable(self) -> list[dict]:
        """Atoms that can be found by intent."""
        return self._atoms("words IS NOT NULL", ())

    def word_stats(self) -> tuple[int, float]:
        """How many atoms have words, and how much these weigh on average."""
        count, mean = self._db.execute("SELECT count(words), avg(words) FROM atoms").fetchone()
        return count, mean or 1.0

    def word_entries(self, word: str) -> list[tuple[int, int, int]]:
        """(atom number, weight of the word, weight of all its words)."""
        row = self._db.execute("SELECT entries FROM words WHERE word = ?", (word,)).fetchone()
        weights = dict(unpack(row[0])) if row else {}
        return [(number, weights[number], total) for number, total in self._db.execute(
            "SELECT n, words FROM atoms WHERE n IN (SELECT value FROM json_each(?))",
            (json.dumps(list(weights)),))]

    def places(self, numbers: Iterable[int]) -> dict[int, tuple[str, str, str]]:
        """Path, qualified name and kind of atoms, by number."""
        return {number: tuple(place) for number, *place in self._db.execute(
            "SELECT n, path, qualname, kind FROM atoms WHERE n IN (SELECT value FROM json_each(?))",
            (json.dumps(list(numbers)),))}

    def atoms_numbered(self, numbers: list[int]) -> list[dict]:
        """Atoms by number, in the order given."""
        return [atom for number in numbers for atom in self._atoms("n = ?", (number,))]

    def in_file(self, path: str) -> list[dict]:
        return self._atoms("path = ?", (path,))

    def members(self, atom: dict) -> list[dict]:
        """Functions and classes defined inside an atom."""
        return self._atoms(
            "path = ? AND start_line >= ? AND end_line <= ? AND kind IN (?, ?) "
            "AND substr(qualname, 1, ?) = ?",
            (atom["path"], atom["start_line"], atom["end_line"], IMPLEMENTATION, TEST,
             len(atom["qualname"]) + 1, f"{atom['qualname']}."))

    def interfaces(self, atom_id: str) -> list[dict]:
        """Commands and environment variables belonging to a function."""
        return self._atoms("implementation = (SELECT n FROM atoms WHERE id = ?)", (atom_id,))

    def file(self, path: str) -> dict | None:
        return next(iter(self._rows(
            "SELECT path, blob, size, language, status, reason, detail FROM files "
            "WHERE path = ?", (path,))), None)

    def lines(self, path: str) -> list[str]:
        """The file as it is in the commit; [] if it was not read."""
        row = self._db.execute("SELECT content FROM files WHERE path = ?", (path,)).fetchone()
        return _lines(_text(row[0])) if row and row[0] is not None else []

    def documents(self, text: str) -> Iterator[tuple[str, list[str]]]:
        """Markdown files containing ``text``, with their lines."""
        for path, content in self._db.execute(
                "SELECT path, content FROM files WHERE language = 'markdown' "
                "AND content IS NOT NULL ORDER BY path").fetchall():
            if text in (whole := _text(content)):
                yield path, _lines(whole)

    def uses(self, atom_ids: Iterable[str], *, forward: bool, among: bool = False) -> list[dict]:
        """Links from (or, not ``forward``, to) any of the atoms; links
        among them are left out, or with ``among`` the only ones. ``line`` and ``kind`` are the source's.
        ``via`` is as in ``links``, or ``decorator``, or
        ``base`` for a class inheriting from the target.
        """
        near, far = ("source", "target") if forward else ("target", "source")
        return self._rows(f"""
            WITH chosen AS (SELECT n FROM atoms WHERE id IN (SELECT value FROM json_each(?)))
            SELECT s.id AS source, t.id AS target, s.kind, line, via, candidates
            FROM links JOIN atoms s ON s.n = source JOIN atoms t ON t.n = target
            WHERE {near} IN chosen AND {far} {"" if among else "NOT"} IN chosen
            ORDER BY s.path, s.start_line, line, t.n""", (json.dumps(list(atom_ids)),))

    def links(self, atom_id: str) -> list[dict]:
        """Definitions and commands a test uses, or the tests using an
        atom: ``test`` and ``target`` are ids, ``line`` is in the test.

        ``via`` is ``call``, ``reference``, or ``helper`` for a use
        inside a helper function of the test's file. With more than one
        of ``candidates`` it is unknown which of them is meant.
        """
        return self._rows("""
            SELECT test.id AS test, target.id AS target, line, via, candidates
            FROM links JOIN atoms test ON test.n = links.source
                       JOIN atoms target ON target.n = links.target
            WHERE test.kind = 'test' AND (test.id = :id OR target.id = :id)
            ORDER BY test.path, test.start_line, line, target.n""", {"id": atom_id})

    def runs(self, atom_id: str | None = None) -> list[dict]:
        """Tests certain to run a definition (or any): ``target`` and
        ``test`` are ids, ``outcomes`` the distinct results observed."""
        rows = self._rows("""
            SELECT target.id AS target, test.id AS test,
                   (SELECT group_concat(DISTINCT outcome) FROM results
                    WHERE results.test = test.n) AS outcomes
            FROM links JOIN atoms test ON test.n = links.source
                       JOIN atoms target ON target.n = links.target
            WHERE test.kind = 'test' AND target.kind = 'implementation' AND candidates = 1
              AND via IN ('call', 'helper') AND (:id IS NULL OR target.id = :id)
            ORDER BY test.path, test.start_line, test.n""", {"id": atom_id})
        for row in rows:
            row["outcomes"] = row["outcomes"].split(",") if row["outcomes"] else []
        return rows

    def failing_tests(self) -> list[dict]:
        return self._atoms("n IN (SELECT test FROM results WHERE outcome IN ('failed', 'error'))",
                           ())

    def link_counts(self) -> dict[str, int]:
        row = self._db.execute("""
            SELECT (SELECT count(*) FROM atoms WHERE kind = 'test'),
                   count(DISTINCT source), count(*)
            FROM links JOIN atoms ON n = source WHERE kind = 'test'""").fetchone()
        return dict(zip(("tests", "linked", "links"), row))

    def reports(self) -> list[dict]:
        """Imported reports, with their cases counted by outcome."""
        reports = self._rows("SELECT * FROM reports ORDER BY n")
        for report in reports:
            number = report.pop("n")
            report["outcomes"] = dict(self._db.execute(
                "SELECT outcome, count(*) FROM results WHERE report = ? GROUP BY outcome",
                (number,)).fetchall())
            report["unmatched"] = self._db.execute(
                "SELECT count(*) FROM results WHERE report = ? AND test IS NULL",
                (number,)).fetchone()[0]
        return reports

    def results(self, atom_id: str) -> list[dict]:
        """Observed cases of a test, one per parameter set and report."""
        return self._rows("""
            SELECT results.name, outcome, results.detail, runtime, reports.name AS report
            FROM results JOIN atoms ON atoms.n = test JOIN reports ON reports.n = report
            WHERE id = ? ORDER BY report, results.rowid""", (atom_id,))

    def calls(self, atom_id: str) -> list[dict]:
        """Calls made by an atom: line, name (None when computed at run
        time), how many definitions the name may refer to, and whether
        a link says what it leads to (``linked``)."""
        return self._rows("""
            SELECT calls.path, line, calls.name, scope, candidates, linked
            FROM calls JOIN atoms ON caller = n WHERE id = ? ORDER BY line, calls.rowid""",
                          (atom_id,))

    def imports(self) -> list[tuple[str, str, str | None]]:
        """(importing file, module as written, imported name or None)."""
        return [tuple(row) for row in self._db.execute(
            "SELECT DISTINCT path, module, name FROM imports ORDER BY path, module, name")]

    def scripts(self) -> tuple[dict[str, TsModule], dict[str, str]]:
        """What was read from the JavaScript and TypeScript files; then the
        text of the settings next to them."""
        modules = {}
        for path, kept in self._db.execute(
                "SELECT path, result FROM files JOIN kept USING (path) WHERE language IN (?, ?) "
                "AND status IN ('ok', 'error') ORDER BY path", SCRIPTS):
            record = FileRecord(path, "", None)
            load(record, kept)
            if record.module:
                modules[path] = record.module
        settings = {path: text for path, content in self._db.execute(
            "SELECT path, content FROM files WHERE status = 'unsupported' "
            "AND content IS NOT NULL ORDER BY path")
            if not (is_template(path) or is_setting(path)) or CONFIG_RE.search(path) and _is_page(path, _text(content))
            for text in [_text(content)]}
        return modules, settings

    def java(self) -> tuple[dict[str, JavaModule], dict[str, str]]:
        """What was read from the Java files; then the text of the settings
        and the XML of mappers."""
        modules = {}
        for path, kept in self._db.execute(
                "SELECT path, result FROM files JOIN kept USING (path) WHERE language = 'java' "
                "AND status IN ('ok', 'error') ORDER BY path"):
            record = FileRecord(path, "", None)
            load(record, kept)
            if record.module:
                modules[path] = record.module
        return modules, {path: _text(content) for path, content in self._db.execute(
            "SELECT path, content FROM files WHERE status = 'unsupported' AND content IS NOT NULL ORDER BY path")
            if is_setting(path)}

    def script_imports(self) -> list[tuple[str, str, str, int, int]]:
        """Of JavaScript and TypeScript: importing file, imported file,
        name or "" for the module, whether only for its types, and
        whether it loads the file even if the name is not used."""
        return [tuple(row) for row in self._db.execute(
            "SELECT * FROM script_imports ORDER BY path, target, name")]

    def candidates(self, call: dict) -> list[dict]:
        """Definitions a call may refer to, matched by name alone.

        A definition in the calling file hides those elsewhere, as in
        the call graph. Even a single candidate is not proof: the call
        may lead outside the repository.
        """
        marks = ", ".join("?" * len(_NOT_CALLABLE))
        return [self._atom(row) for row in self._rows(f"""
            SELECT *, NULL AS implementation_id FROM atoms
            WHERE name = ? AND kind != 'interface'
              AND language = (SELECT language FROM files WHERE path = ?)
              AND (? = 'repo' OR path = ?) AND type NOT IN ({marks})
            ORDER BY path, start_line, n""",
            (call["name"], call["path"], call["scope"], call["path"], *_NOT_CALLABLE))]
