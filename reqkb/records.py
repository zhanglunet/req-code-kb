"""What was read from one file, and keeping it for the next snapshot.

Reading a file depends on its content, its path and the code reading it,
and on nothing else in the repository. As long as these stay the same,
the next snapshot takes the kept result; everything that involves other
files is worked out anew each time.
"""

from __future__ import annotations

import hashlib
import json
import platform
import zlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import metadata
from pathlib import Path

from .javaread import JavaModule
from .testlinks import Command, Module, Use
from .tsread import TsModule


@dataclass
class Atom:
    kind: str
    type: str
    name: str
    qualname: str
    start_line: int
    end_line: int
    signature: str | None = None
    missing: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)
    implementation: int | None = None  # index of that atom in the same file
    words: Counter | None = None  # weighed, for finding it by intent


@dataclass
class FileRecord:
    path: str
    blob: str
    size: int | None
    language: str | None = None
    status: str = "ok"
    reason: str | None = None
    detail: str | None = None
    atoms: list[Atom] = field(default_factory=list)
    # (index into atoms or None, called name or None, line)
    calls: list[tuple[int | None, str | None, int]] = field(default_factory=list)
    imports: list[tuple[str, str | None, int]] = field(default_factory=list)
    module: Module | TsModule | JavaModule | None = None  # for linking uses across files
    content: bytes | None = None  # compressed text, if the file was read
    digest: str | None = None  # of the text, if long enough to look for copies
    kept: bytes | None = None  # all this for the next snapshot, see ``dump``

    def mark(self, status: str, reason: str, detail: str | None = None) -> None:
        self.status, self.reason, self.detail = status, reason, detail


def parser_versions(languages: Iterable[str]) -> dict[str, str]:
    """Installed packages; ``languages`` are the ones read by Tree-sitter."""
    versions = {}
    for package in ["tree-sitter", *(f"tree-sitter-{name}" for name in languages)]:
        if languages:
            try:
                versions[package] = metadata.version(package)
            except metadata.PackageNotFoundError:
                versions[package] = "unknown"
    return versions


@lru_cache(maxsize=1)
def _code_digest() -> str:
    """Of all of reqkb: its version number stays the same between releases."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(f"{path.name}\0".encode() + path.read_bytes() + b"\0")
    return digest.hexdigest()


def readers(languages: Iterable[str]) -> dict[str, str]:
    """What reads each language; a kept result is good for the same one."""
    ours = f"reqkb {_code_digest()}, python {platform.python_version()}"
    found = {"python": ours, "markdown": ours}
    for name in languages:
        versions = parser_versions([name])
        if "unknown" not in versions.values():
            found[name] = ", ".join([ours, *map(" ".join, versions.items())])
    return found


def dump(record: FileRecord) -> bytes:
    """What reading the file gave. To be called before atoms of other
    files are taken into account."""
    module = record.module
    return zlib.compress(json.dumps([
        record.status, record.reason, record.detail, record.digest,
        [list(vars(atom).values()) for atom in record.atoms], record.calls, record.imports,
        module and (vars(module) if isinstance(module, TsModule | JavaModule) else [
            module.definitions, list(module.classes.items()), module.exports,
            sorted(module.properties), sorted(module.lazy), module.stars,
            *([(index, [list(vars(use).values()) for use in uses])
               for index, uses in table.items()] for table in (module.uses, module.others)),
            [(c.function, c.interface, c.name, c.parameters, None, c.parent)
             for c in module.commands],
            module.attached]),
    ], separators=(",", ":")).encode("ascii"))


def load(record: FileRecord, kept: bytes) -> None:
    """Fill in a record from what ``dump`` gave for the same file."""
    (record.status, record.reason, record.detail, record.digest,
     atoms, calls, record.imports, module) = json.loads(zlib.decompress(kept))
    record.kept = kept
    record.atoms = [Atom(*values) for values in atoms]
    for atom in record.atoms:
        atom.words = None if atom.words is None else Counter(atom.words)
    record.calls = [tuple(call) for call in calls]
    if isinstance(module, dict):
        record.module = (JavaModule if "java" in module else TsModule)(**module)
    elif module:
        (definitions, classes, exports, properties, lazy, stars,
         tests, others, commands, attached) = module
        uses, other_uses = ({index: [Use(*values) for values in found] for index, found in table}
                            for table in (tests, others))
        record.module = Module(
            definitions, dict(classes), exports, set(properties), set(lazy), stars,
            uses, other_uses, [Command(*values) for values in commands], attached)
