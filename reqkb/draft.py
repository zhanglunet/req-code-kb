"""A first ``ontology/`` directory in the format of ontology-core, from
the tables of the code (docs/ontology.md).

The code knows which tables there are, what is in them and who uses
them. It does not know what they mean for the business. Whatever is not
declared in the code is either left out or marked, and listed in
review.md for a person to settle.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Collection

from . import confirm
from .atoms import SnapshotError
from .chain import MENTION, OPERATIONS, WRITE, _snake, noun, reach, tables_of
from .ddl import INTEGER, NUMBER, STRING, Made, Schema
from .entries import PAGE
from .interfaces import DYNAMIC

CORE_VERSION = "0.4.0"
OPEN = "待确认"
REVIEW = confirm.REVIEW
# The concepts of ontology-core 0.4.0; no entity may have the same name.
_CORE = {"Agent", "Capability", "Contract", "Decision", "Document", "Evidence", "Meeting", "Organization",
         "Permission", "Person", "Project", "Task"}
_ALIKE = {"todo": "Task", "user": "Person", "employee": "Person", "member": "Person", "people": "Person",
          "department": "Organization", "company": "Organization", "org": "Organization", "doc": "Document"}
_SAME_PLURAL = {"series", "news", "species", "data", "status", "address", "access", "process", "progress"}
DECLARED, JOINED = "declared", "joined"
_SHOWN = 6


def draft(schema: Schema, chains: dict, *, namespace: str, known: dict | None = None,
          only: Collection[str] = ()) -> dict:
    """The entities with their evidence. ``known`` are the objects of an
    ontology the project has: their names stay as they are."""
    used, direct = _uses(chains)
    tables = {name: schema.tables[name] for name in schema.tables}
    unmade = {}  # used, but nothing says how it is made
    of_code: dict[str, str] = {}  # as the code names a table -> as it is made
    for name in used.keys() | direct.keys():
        made = _made(schema, name)
        if made is None and name != DYNAMIC and name not in schema.views:
            place = chains["tables"].get(name) or {"path": "", "line": 0, "model": ""}
            made = tables[name] = Made(name, place["path"], place["line"], model=place["model"])
            unmade[name] = [[use["path"], use["line"]] for use in direct[name]]
        if made:
            of_code[name] = made.name
    if lost := [name for name in only if name not in tables and name not in of_code]:
        raise SnapshotError(f"没有这张表：{'、'.join(lost)}。不加 --table 运行一次，会列出全部。")
    asked = {of_code.get(name, name) for name in only}
    # Tables that only join two others are written as a relation.
    between = {f"{made.name}_{name}" for made in tables.values() for name, *_ in made.many}
    # In a project that makes its tables, others are often names inside a query.
    if len(unmade) == len({*of_code.values()}):
        unmade = {}
    left_out = between | unmade.keys()
    chosen = sorted(asked or {*of_code.values()} - left_out)
    objects = {o["table"]: o for o in (known or {"objects": ()})["objects"] if o["table"]}
    objects = {of_code.get(name, name): o for name, o in objects.items()}
    types = _types({name: tables[name] for name in chosen}, objects)
    relations = _relations(schema, tables)
    entities = [_entity(tables[name], types, objects.get(name), relations[name], [
        use for code, made in of_code.items() if made == name for use in used[code]],
        [use for code, made in of_code.items() if made == name for use in direct[code]], tables) for name in chosen]
    entities.sort(key=lambda e: (-len(e["code"]), -len(e["entries"]), e["table"]))
    return {
        "namespace": namespace, "repo": chains["repo"], "commit": chains["commit"], "noun": noun(chains),
        "entities": entities,
        "unused": sorted(name for name in schema.tables if name not in of_code.values() and name not in chosen
                         and schema.tables[name].path),
        "left": sorted({*of_code.values()} - {*chosen} - left_out),
        "unmade": {name: places for name, places in sorted(unmade.items()) if name not in chosen},
        "between": sorted(between & {*of_code.values()} - {*chosen}),
        "views": {name: list(place) for name, place in sorted(schema.views.items())},
        "dynamic": bool(used.get(DYNAMIC) or direct.get(DYNAMIC)),
        "not_enabled": chains.get("not_enabled", [])}


def namespace_of(repo: str) -> str:
    name = re.sub(r"[^a-z0-9]+", "-", repo.rstrip("/").rpartition("/")[2].lower()).strip("-")
    return name if name and name != "core" else "app"


def _made(schema: Schema, name: str) -> Made | None:
    if name in schema.tables:
        return schema.tables[name]
    short = name.rpartition(".")[2].casefold()
    found = [t for n, t in schema.tables.items() if n.casefold() == name.casefold()
             or n.rpartition(".")[2].casefold() == short and "" in (n.rpartition(".")[0], name.rpartition(".")[0])]
    return found[0] if len(found) == 1 else None


def _uses(chains: dict) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """By table: the starting points that lead to it, with the number of
    calls on the way, and the functions that read or write it."""
    used, direct = defaultdict(list), defaultdict(list)
    for route in chains["routes"]:
        if route["kind"] == PAGE:  # they come through an endpoint
            continue
        ways = reach(chains, route)
        steps: dict[int, int] = {}

        def far(at: int | None) -> int:
            path = []
            while at is not None and at not in steps and at not in path:
                path.append(at)
                at = ways[at].before
            base = steps.get(at, -1)
            for more, step in enumerate(reversed(path), 1):
                steps[step] = base + more
            return steps[path[0]] if path else base

        for table, entry in tables_of(chains, route).items():
            used[table].append({"name": f"{route['method']} {route['url']}".strip().replace(DYNAMIC, "〈运行时确定〉"),
                                "kind": route["kind"], "how": sorted(entry["how"]), "sure": entry["sure"],
                                "far": min(map(far, entry["steps"])), "path": route["path"], "line": route["line"]})
    for step in chains["steps"]:
        for table in dict.fromkeys(access["table"] for access in step["tables"]):
            how = {a["how"] for a in step["tables"] if a["table"] == table}
            if how - {MENTION}:
                direct[table].append({"name": step["name"], "path": step["path"], "line": step["line"],
                                      "how": sorted(how), "sure": True})
    return used, direct


# --- names ----------------------------------------------------------------------------

def _single(word: str) -> str:
    if word in _SAME_PLURAL or not word.endswith("s") or word.endswith(("ss", "us", "is")):
        return "person" if word == "people" else word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    return word[:-2] if word.endswith(("sses", "xes", "ches", "shes")) else word[:-1]


def _words(name: str) -> list[str]:
    return [w for w in re.split(r"[^A-Za-z0-9]+", _snake(name.rpartition(".")[2])) if w]


def _types(tables: dict[str, Made], objects: dict[str, dict]) -> dict[str, str]:
    """The type each table gets, no two the same."""
    found = {name: objects[name]["type"] for name in tables if name in objects}
    for name, made in tables.items():
        if name in found:
            continue
        words = _words(name)
        type_ = made.model if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", made.model) else "".join(
            w.capitalize() for w in [*words[:-1], *map(_single, words[-1:])])
        if not re.match(r"[A-Za-z]", type_):
            type_ = "Table" + type_
        if type_ in _CORE:
            type_ += "Record"
        base, number = type_, 2
        while type_ in found.values():
            type_, number = f"{base}{number}", number + 1
        found[name] = type_
    return found


def _alike(name: str) -> str:
    """The concept of the core that a name may stand for."""
    last = _single((_words(name) or [""])[-1])
    return next((c for c in _CORE if c.lower() == last), _ALIKE.get(last, ""))


# --- relations ------------------------------------------------------------------------

def _relations(schema: Schema, tables: dict[str, Made]) -> dict[str, dict[str, dict]]:
    """By table and column: the table it points to, and why."""
    found: dict[str, dict[str, dict]] = defaultdict(dict)
    for made in tables.values():
        for column in made.columns.values():
            if column.to:
                other = _made(schema, column.to[0])
                found[made.name][column.name] = {
                    "table": other.name if other else column.to[0], "why": DECLARED, "at": [[column.path, column.line]]}
    also: dict[tuple[str, str], dict[str, list]] = defaultdict(dict)
    shared: dict[tuple[str, str], dict[str, list]] = defaultdict(dict)
    for (one, other), places in schema.joins.items():
        ends = [(a, b) for a, b in ((one, other), (other, one)) if _leads(tables, a, b)]
        if len(ends) == 1:
            (table, column), (to, key) = ends[0]
            # Both may keep the key of a third: runs.task_id = notes.task_id.
            into = shared if column == key else also
            into[table, column][to] = [list(place) for place in places]
    for (table, column), targets in sorted(also.items()):
        if column not in found[table]:
            # With several, the one joined in the most places comes first.
            order = sorted(targets, key=lambda to: (-len(targets[to]), to))
            found[table][column] = {"table": order[0], "why": JOINED, "at": targets[order[0]], "others": order[1:]}
    for (table, column), targets in sorted(shared.items()):
        if column in found[table]:
            continue
        thirds = {to: found[to][column]["table"] if column in found[to] else _guess(tables, tables[to], column)
                  for to in targets}
        if len(ends := {third for third in thirds.values() if third}) == 1:
            found[table][column] = {"table": ends.pop(), "why": JOINED, "by": sorted(targets),
                                    "at": [at for to in sorted(targets) for at in targets[to]], "others": []}
    return found


def _leads(tables: dict[str, Made], one: tuple[str, str], other: tuple[str, str]) -> bool:
    """Whether a column keeps the key of a row of the other table."""
    if not tables[other[0]].is_key(other[1]):
        return False
    return not tables[one[0]].is_key(one[1]) or _words(other[1])[-1:] == ["id"] and len(_words(other[1])) == 1 \
        and one[1] != other[1]


def _guess(tables: dict[str, Made], made: Made, column: str) -> str:
    """The one table that ``series_id`` sounds like."""
    words = _words(column)
    if len(words) < 2 or words[-1] != "id":
        return ""
    stem = [*words[:-2], _single(words[-2])]
    ends = [(name, [*w[:-1], _single(w[-1])]) for name in tables if (w := _words(name))]
    same = [name for name, w in ends if w == stem] or [name for name, w in ends if w[-len(stem):] == stem]
    return same[0] if len(same) == 1 and same[0] != made.name else ""


# --- one entity -----------------------------------------------------------------------

def _entity(made: Made, types: dict[str, str], known: dict | None, relations: dict[str, dict],
            entries: list[dict], code: list[dict], tables: dict[str, Made]) -> dict:
    type_ = types[made.name]
    found = {"type": type_, "table": made.name, "model": made.model, "path": made.path, "line": made.line,
             "label": known["label"] if known and known["label"] else made.label, "known": known is not None,
             "extends": (known or {}).get("extends", ""),
             "says": made.says, "alike": "" if known else _alike(type_.removesuffix("Record")), "key": made.key,
             "attributes": [], "relations": [], "guesses": [], "problems": list(made.problems),
             "entries": sorted(entries, key=lambda e: (not e["sure"], e["far"], WRITE not in e["how"], e["name"])),
             "code": sorted(code, key=lambda e: (WRITE not in e["how"], e["name"], e["path"]))}
    taken = {"id"}
    for column in made.columns.values():
        place = {"column": column.name, "path": column.path, "line": column.line, "says": column.says}
        if link := relations.get(column.name):
            name = re.sub(r"_?(?:id|ID|Id)$", "", column.name) or column.name
            name = column.name if name in taken or name in made.columns and name != column.name else name
            found["relations"].append(place | link | {
                "name": name, "to": types.get(link["table"], ""), "type": column.kind})
        elif made.key == [column.name]:
            continue
        else:
            name = column.name if column.name not in taken else column.name + "_value"
            found["attributes"].append(place | {
                "name": name, "type": column.kind, "written": column.written, "enum": column.enum,
                "meanings": column.meanings, "unique": column.unique})
            if to := _guess(tables, made, column.name):
                link = re.sub(r"_?(?:id|ID|Id)$", "", column.name)
                found["guesses"].append(place | {
                    "table": to, "to": types.get(to, ""), "type": column.kind,
                    "name": column.name if link in made.columns else link})
        taken.add(name)
    for name, table, path, line in made.many:
        if name not in taken:
            found["relations"].append({"column": "", "path": path, "line": line, "says": "", "table": table,
                                       "why": DECLARED, "at": [[path, line]], "name": name,
                                       "to": types.get(table, "")})
    return found


# --- the files ------------------------------------------------------------------------

def files(found: dict, manifest: dict | None = None) -> dict[str, str]:
    """The six files of ontology-core, and what is left to settle: for
    those who read code, and as questions for those who do not."""
    model, mappings = {}, {}
    for one in found["entities"]:
        core = one["type"].startswith("core:")
        table = one["table"].rpartition(".")[2]
        mapping: dict = {"table": table}
        if table != one["table"]:
            mapping["source"] = one["table"]
        if one["label"]:
            mapping["label"] = one["label"]
        # Names of attributes of a core concept are the core's, not ours.
        fields = {"id": one["key"][0]} if len(one["key"]) == 1 and one["key"] != ["id"] else {}
        if not core:
            fields |= {r["name"]: r["column"] for r in one["relations"] if r["to"] and r["column"]
                       and r["column"] != r["name"]}
            fields |= {a["name"]: a["column"] for a in one["attributes"] if a["column"] != a["name"]}
            model[one["type"]] = _model(one)
        if fields:
            mapping["fields"] = fields
        mappings[one["type"]] = mapping
    made = "由 reqkb 从代码生成的初稿。哪些确认过、哪些还没有，看 review.md。"
    documents = {
        "manifest.json": {"namespace": found["namespace"], "core_version": CORE_VERSION, "owner": OPEN,
                          "data_scope": {"visibility": OPEN}} | (manifest or {}),
        "model.json": {"entities": model, "notes": made},
        "mappings.json": {"mappings": mappings, "notes": made},
        "capabilities.json": {"capabilities": {}, "notes": "哪些能力要对外提供由人决定，读写每张表的接口列在 review.md。"},
        "aliases.json": {"aliases": {}},
        "probes.json": {"probes": [{"question": f"{OPEN}：写 3 到 5 个建好以后必须答得对的问题",
                                    "expect": f"{OPEN}：由业务人员给出答案"}]}}
    asked = confirm.questions(found)
    return {name: json.dumps(document, ensure_ascii=False, indent=2) + "\n"
            for name, document in (documents | {confirm.QUESTIONS: asked}).items()} | {
                REVIEW: review(found), confirm.PAGE_FILE: confirm.page(asked)}


def _model(one: dict) -> dict:
    attributes, relations, notes = {}, {}, []
    for a in one["attributes"]:
        spec: dict = {"enum": a["enum"]} if a["enum"] else {"type": a["type"]}
        if a["meanings"]:
            spec["meanings"] = a["meanings"]
        if a["type"] in (INTEGER, NUMBER) and not a["enum"]:
            spec["unit"] = OPEN
        if a["unique"]:
            spec["unique"] = True
        if a["says"]:
            spec["notes"] = a["says"]
        attributes[a["name"]] = spec
    for r in one["relations"]:
        if r["to"]:
            relations[r["name"]] = r["to"]
            if r["why"] == JOINED:
                notes.append(confirm.joined_note(r["name"]))
    found: dict = {"extends": one["extends"]} if one["extends"] else {}
    if one["says"]:
        notes.insert(0, one["says"])
    if attributes:
        found["attributes"] = attributes
    if relations:
        found["relations"] = relations
    if notes:
        found["notes"] = "\n".join(notes)
    return found


def _place(path: str, line: int) -> str:
    return f"`{path}:{line}`" if path else "代码里没有找到它的定义"


def _some(names: list[str], most: int = _SHOWN) -> str:
    return "、".join(names[:most]) + (f" 等 {len(names)} 个" if len(names) > most else "")


def _how(use: dict) -> str:
    return "、".join(word for how, word in OPERATIONS.items() if how in use["how"] and (
        how != MENTION or use["how"] == [MENTION]))


def title(one: dict) -> str:
    return f"{one['label']}（{one['type']}）" if one["label"] else one["type"]


def questions(one: dict) -> list[str]:
    """What the code does not settle about an entity."""
    asked = []
    if not one["label"]:
        asked.append("业务上叫什么？写进 mappings.json 的 `label`。")
    if one["alike"]:
        asked.append(f"是不是 `core:{one['alike']}`？只是名字像。是同一个概念就直接用它，是其中一种就写 `extends`，都不是就不用改。")
    if one["type"].startswith("core:") and (rest := [f"`{p['column'] or p['name']}`" for p in (
            *one["attributes"], *one["relations"])]):
        asked.append(f"直接用了 {one['type']}，表里的这些字段没有写进去：{_some(rest, 12)}。需要的话要另建一个扩展它的对象。")
        return asked + one["problems"]
    if not one["attributes"] and not one["relations"]:
        asked.append("没有读出它的字段，要自己补。")
    if one["key"][1:]:
        asked.append(f"主键由 {'、'.join(one['key'])} 共同组成，编号怎么取？")
    elif not one["key"]:
        asked.append("没有查到主键，用什么当编号？")
    for r in one["relations"]:
        where = "、".join(_place(*at) for at in r["at"][:2])
        if not r["to"]:
            asked.append(f"`{r['column'] or r['name']}` 指向表 {r['table']}，那张表不在初稿里，关系没有写。依据：{where}")
        elif r["why"] == JOINED:
            others = f"，也和 {'、'.join(r['others'])} 联过" if r["others"] else ""
            why = f"只看到它和 {'、'.join(r['by'])} 的同名列相等，再推到这张表" if r.get("by") else "只在联表查询里这样用"
            asked.append(f"`{r['column']}` 是不是指向 {r['to']}？代码没有声明外键，{why}{others}。依据：{where}")
    for g in one["guesses"]:
        asked.append(f"`{g['column']}` 是不是指向表 {g['table']}？只是名字像，没有写进初稿。{_place(g['path'], g['line'])}")
    if units := [f"`{a['name']}`" for a in one["attributes"] if a["type"] in (INTEGER, NUMBER) and not a["enum"]]:
        asked.append(f"这些数字的单位是什么（没有单位写 none）：{_some(units, 12)}")
    if times := [f"`{a['name']}`" for a in one["attributes"] if a["type"] == STRING and not a["enum"]
                 and re.search(r"(?:_at|_date|_time|_on|_day)$|^date$", _snake(a["name"]))]:
        asked.append(f"名字像时间，但存成了文字，是日期（date）还是日期加时间（datetime）：{_some(times, 12)}")
    if codes := [a for a in one["attributes"] if a["enum"] and not a["meanings"]]:
        asked.append("这些取值各是什么意思：" + "；".join(
            f"`{a['name']}`（{_some(a['enum'], 10)}）" for a in codes))
    return asked + one["problems"]


def review(found: dict) -> str:
    entities = found["entities"]
    lines = [f"# 本体初稿：{found['repo']}", "",
             f"从提交 `{found['commit'][:7]}` 的代码生成，有 {len(entities)} 个候选对象，按直接读写它的函数从多到少排。"
             "只读了代码，没有连数据库，也没有经过人确认。", "",
             "**先删再改**：只留下业务上真正关心的对象，日志、锁和同步状态这类技术表从 model.json 和 mappings.json 里一起删掉。"
             "代码里没有的业务概念要自己加。",
             "", f"**请业务人员确认**：把 `{confirm.PAGE_FILE}` 发给业务同事，打开就能填，不用看这份文件。"
             f"发之前先在 `{confirm.QUESTIONS}` 里补上中文名称，再运行 `reqkb confirm`。", "", "改完用 ontology-core 的 `tools/validate.py` 检查格式；格式通过不等于内容正确。", ""]
    lines += [f"| 对象 | 表 | 直接读写它的函数 | 会用到它的{found['noun']} | 要确认 |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {title(one)} | `{one['table']}` | {len(one['code'])} | {len(one['entries'])} | {len(questions(one))} |"
              for one in entities]
    for one in entities:
        lines += ["", f"## {title(one)}", "", f"表 `{one['table']}`，{_place(one['path'], one['line'])}"
                  + (f"，代码里的类是 `{one['model']}`" if one["model"] else "")
                  + ("。名字沿用项目已有的本体。" if one["known"] else "。")]
        if one["says"]:
            lines += ["", *(f"> {line}" for line in one["says"].split("\n"))]
        if asked := questions(one):
            lines += ["", "要确认：", "", *(f"- {question}" for question in asked)]
        if sure := [r for r in one["relations"] if r["to"] and r["why"] == DECLARED]:
            lines += ["", "代码里声明的关系：", "", *(
                f"- `{r['name']}` → {r['to']}，{_place(*r['at'][0])}" for r in sure)]
        for uses, words in ((one["code"], "直接读写它的函数，能看出有哪些操作"),
                            (one["entries"], f"会用到它的{found['noun']}，离得近的在前")):
            lines += ["", f"{words}：", "", *(
                f"- {use['name']}（{_how(use)}{'' if use['sure'] else '，不一定走到'}）{_place(use['path'], use['line'])}"
                for use in uses[:_SHOWN])] if uses else []
            if (more := len(uses) - _SHOWN) > 0:
                lines.append(f"- 还有 {more} 个，运行 `reqkb chain {one['table']}` 看全部")
    lines += _missing(found)
    return "\n".join(lines) + "\n"


def _missing(found: dict) -> list[str]:
    parts = []
    if found["unused"]:
        parts.append(f"有定义、但没查到代码用到的表，没有写进初稿：{'、'.join(f'`{n}`' for n in found['unused'])}")
    if found["unmade"]:
        parts.append("代码读写了、但没找到定义的，可能是查询里的临时名字，也可能是别处建的表。要写进来就加 `--table`："
                     + "、".join(f"`{n}`" + (f"（{_place(*places[0])}）" if places else "")
                                for n, places in found["unmade"].items()))
    if found["left"]:
        parts.append(f"这次没有选的表：{'、'.join(f'`{n}`' for n in found['left'])}")
    if found["between"]:
        parts.append(f"只连接两张表的，已写成关系：{'、'.join(f'`{n}`' for n in found['between'])}")
    if found["views"]:
        parts.append("数据库视图不当作对象：" + "、".join(f"`{n}`" for n in found["views"]))
    if found["dynamic"]:
        parts.append("有的表名要到运行时才确定，可能漏了对象。")
    if found["not_enabled"]:
        from .impact import how_to_enable  # needs chain.py too

        parts.append(how_to_enable(found["not_enabled"]))
    parts = [part.rstrip("。") + "。" for part in parts]
    return ["", "## 没有写进初稿的", "", *(f"- {part}" for part in parts)] if parts else []


def summary(found: dict) -> list[str]:
    entities = found["entities"]
    relations = [r for one in entities for r in one["relations"] if r["to"]]
    joined = sum(r["why"] == JOINED for r in relations)
    unread = [one["table"] for one in entities if not one["attributes"] and not one["relations"]]
    return [f"候选对象 {len(entities)} 个，属性 {sum(len(one['attributes']) for one in entities)} 个，"
            f"关系 {len(relations)} 个（{len(relations) - joined} 个有外键，{joined} 个只从联表查询看出来，要确认）。",
            *([f"没有读出字段的表 {len(unread)} 张：{_some(unread)}"] if unread else []),
            *([f"代码读写了 {len(found['unmade'])} 个没找到定义的名字，没有写进去：{_some([*found['unmade']])}"]
              if found["unmade"] else []),
            *([f"另有 {len(found['unused'])} 张表没查到代码用到，没有写进去。"] if found["unused"] else [])]

