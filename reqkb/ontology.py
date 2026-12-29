"""Business objects of a project and the tables they are stored in, read
from an ``ontology/`` directory in the format of ontology-core
(docs/ontology.md).

The table is where the two meet: the directory says what a table means,
the call chains say which code uses it. An object whose table the code
does not show is kept and told, never matched by likeness.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from .atoms import SnapshotError

FOLDER = "ontology"
MANIFEST, MODEL, MAPPINGS, ALIASES = "manifest.json", "model.json", "mappings.json", "aliases.json"
MAJOR = "0"  # of the core versions whose format is known
_CORE = "core:"
_PREFIX = "object:"


def load(read: Callable[[str], bytes | None], where: str, *, asked: bool = False) -> dict | None:
    """What the directory says; None if there is none. Another directory
    of that name is not one, unless it was ``asked`` for.
    ``read`` gives a file of it, or None."""
    manifest = _parse(read(MANIFEST))
    if not is_manifest(manifest):
        if asked:
            raise SnapshotError(f"{where} 不是 ontology-core 格式的目录：{MANIFEST} 要写明 namespace 和 core_version。")
        return None
    found = {}
    for name, key in ((MAPPINGS, "mappings"), (MODEL, "entities"), (ALIASES, "aliases")):
        text = read(name)
        document = _parse(text)
        section = document.get(key, {}) if isinstance(document, dict) else None
        if text is None and name != MAPPINGS:
            section = {}
        if not isinstance(section, dict):
            raise SnapshotError(f"读不了业务对象文件 {where}/{name}：要是 JSON，里面的 {key} 要是对象。")
        found[key] = section
    version = str(manifest["core_version"])
    return found | {"namespace": str(manifest["namespace"]), "problems": [] if version.split(".")[0] == MAJOR else [
        f"core_version 是 {version}，这里只认得 {MAJOR}.x 的格式，下面的结果可能不对。"]}


def is_manifest(document) -> bool:
    return isinstance(document, dict) and {"namespace", "core_version"} <= document.keys()


def _parse(text: bytes | None):
    try:
        return None if text is None else json.loads(text)
    except ValueError:
        return None


def link(ontology: dict, tables: dict[str, dict]) -> dict:
    """The objects, each with the table of the code it is stored in."""
    objects = []
    for type_ in sorted({*ontology["mappings"], *ontology["entities"]}):
        mapping = _dict(ontology["mappings"].get(type_))
        name = type_.removeprefix(_CORE)
        label = _text(mapping.get("label")) or _text(_dict(ontology["entities"].get(type_)).get("label"))
        known = {_plain(n) for n in (name, type_, label) if n}
        # An alias may also rename a value or point to an ID: not for here.
        aliases = sorted(a for a, to in ontology["aliases"].items()
                         if isinstance(to, str) and _plain(to) in known and _plain(a) not in known)
        # The source is the place itself, the table may be the name of an export.
        stored = [text for key in ("source", "table") if (text := _text(mapping.get(key)))]
        table, problem = None, "mappings.json 里没有写明它存在哪张表"
        for text in stored:
            fits = _fitting(text, tables)
            if len(fits) == 1:
                table, problem = fits[0], ""
                break
            if fits:
                problem = f"{text} 对得上几张表：{'、'.join(fits)}，请在 source 里写全"
                break
        else:
            if stored:
                problem = f"代码里没有查到读写 {'、'.join(stored)} 的地方"
        objects.append({"type": type_, "name": name, "label": label, "aliases": aliases,
                        "stored": stored, "table": table, "problem": problem})
        if extends := _text(_dict(ontology["entities"].get(type_)).get("extends")):
            objects[-1]["extends"] = extends
        related = _dict(_dict(ontology["entities"].get(type_)).get("relations")).values()
        objects[-1]["related"] = sorted({to for to in related if isinstance(to, str)})
    return {"namespace": ontology["namespace"], "objects": objects, "problems": ontology["problems"]}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _plain(name: str) -> str:
    """Spellings that differ only in case or spacing are the same."""
    return " ".join(name.split()).casefold()


def _fitting(stored: str, tables: dict[str, dict]) -> list[str]:
    """The tables a mapping means: ``shop.orders`` is ``orders``, where
    either side leaves out the database or schema, but not ``crm.orders``."""
    wanted = stored.casefold().split(".")
    found = []
    for name in sorted(tables):
        parts = name.casefold().split(".")
        if parts == wanted:
            return [name]
        short = min(len(parts), len(wanted))
        if parts[-short:] == wanted[-short:]:
            found.append(name)
    return found


def named(ontology: dict | None, query: str, *, own: bool = False) -> list[dict]:
    """The objects a question names; ``own`` leaves out the bare type,
    which is often the name of a class too."""
    if not ontology:
        return []
    asked = _plain(query)
    sure = asked.startswith(_PREFIX)
    asked = asked.removeprefix(_PREFIX).strip()

    def names(one: dict) -> set[str]:
        found = {one["type"], one["label"], f"{ontology['namespace']}:{one['name']}", *one["aliases"]}
        bare = {one["name"]}
        return {_plain(n) for n in (found - bare if own and not sure else found | bare) if n}

    return [o for o in ontology["objects"] if asked in names(o)]


def spelled(found: dict) -> str:
    """The way to ask for this object and nothing else."""
    return _PREFIX + found["type"]


def of_table(ontology: dict | None, table: str) -> list[dict]:
    return [o for o in (ontology or {"objects": ()})["objects"] if o["table"] == table]


def title(found: dict) -> str:
    """决定（Decision）"""
    return f"{found['label']}（{found['name']}）" if found["label"] else found["name"]


def with_names(ontology: dict | None, table: str) -> str:
    """decisions「决定」"""
    names = "、".join(o["label"] or o["name"] for o in of_table(ontology, table))
    return f"{table}「{names}」" if names else table


def summary(ontology: dict | None) -> list[str]:
    if not ontology:
        return []
    objects = ontology["objects"]
    lost = [o for o in objects if not o["table"]]
    return [*ontology["problems"],
            f"业务对象 {len(objects)} 个，{len(objects) - len(lost)} 个对上了代码用到的表。" + ("没对上的：" if lost else ""),
            *(f"  {title(o)}：{o['problem']}" for o in lost)]
