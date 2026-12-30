"""One question to a trace, answered as text or JSON: what a file or
function was changed for and who uses it, or what a requirement wrote."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Set

from . import ontology
from .affected import Affected, in_order, in_words
from .atoms import SnapshotError
from .chain import SURE
from .entries import HTTP
from .requests import ENDPOINT
from .trace import key_of
from .treesitter import EXTENSIONS, SCRIPTS

STATES = {"on": "接进了程序", "alone": "只能单独运行", "off": "写好了，但程序没用到",
          "apart": "代码在程序包外面，不知道怎么运行", "unread": "代码没有分析，不知道有没有接进程序",
          "nil": "不含程序代码"}
LIMIT = "只列源码里能确定的调用和导入。按名字动态调用的看不出来，实际波及面可能更大。"
UNREAD = "只分析能解析的 Python、Java、JavaScript 和 TypeScript 文件，别的文件请用文本搜索确认谁在用。"
WEB_LIMIT = "接口、任务、命令和表按源码推出，Django 的中间件、信号和模板算在内，Flask 和 FastAPI 的不算，" \
            "Spring 的拦截器、过滤器和切面只算认得出登记写法的。"
BY_NAME = "“可能”的只是名字相同，看不出是不是它，请打开这些行确认。"
_MOST = 20  # shown per list
# (path, name, lines settled) -> other lines by file that may use it
ByName = Callable[[str, str, Set[tuple[str, int]]], dict[str, list[int]]]


def look_up(data: dict, query: str, by_name: ByName | None = None) -> dict:
    """The answer, or under ``candidates`` what else was meant.
    ``by_name`` finds what may use a method, going by its name alone."""
    view = _View(data, by_name)
    query = query.strip().removeprefix("./")
    if (key := _key(query, data["exact"])) in view.requirements:
        return view.requirement(key)
    # PRD-4 where PRD-04 and PRD-004 are two.
    alike = [r["name"] for k, r in view.requirements.items() if key and _key(k) == _key(query)]
    if query in data["files"]:
        return view.file(query)
    if objects := ontology.named(view.ontology, query, own=True):
        return view.object(objects[0]) if len(objects) == 1 else {
            "kind": "unclear", "query": query, "candidates": [ontology.spelled(o) for o in objects]}
    tables = view.table_names(query.removeprefix("table:"))
    if query.startswith("table:"):
        return view.table(tables[0]) if len(tables) == 1 else {
            "kind": "unclear", "query": query, "candidates": [f"table:{t}" for t in tables]}
    # User is the class; the table user is meant by its own spelling, or
    # where nothing else fits.
    exact = [t for t in tables if query in (t, t.rpartition(".")[2])]
    path, _, name = query.rpartition(":")
    ends = [p for p in data["files"] if p.endswith("/" + query)]
    known = [(p, d["name"]) for p, f in data["files"].items() for d in f["defs"]
             if not path or p == path or p.endswith("/" + path)]
    called = [(p, n) for p, n in known if n == name] \
        or [(p, n) for p, n in known if n.endswith("." + name)]
    tables = exact if ends or called else tables
    objects = ontology.named(view.ontology, query)
    if len(objects) == 1 and not alike and not ends and not called \
            and set(tables) <= {objects[0]["table"]}:
        return view.object(objects[0])
    if len(ends) + len(called) + len(tables) == 1:
        found = view.table(tables[0]) if tables else \
            view.file(ends[0]) if ends else view.definition(*called[0])
        return found | ({"also": [ontology.spelled(o) for o in objects]} if objects else {})
    return {"kind": "unclear", "query": query,
            "candidates": [*alike, *ends, *(f"{p}:{n}" for p, n in called),
                           *(f"table:{t}" for t in tables),
                           *(ontology.spelled(o) for o in objects)]}


def _key(query: str, exact: Collection[str] = ()) -> str | None:
    try:
        return key_of(query, exact)
    except SnapshotError:
        return None


class _View:
    def __init__(self, data: dict, by_name: ByName | None = None) -> None:
        self.data, self.files, self.by_name = data, data["files"], by_name
        self.requirements = {r["key"]: r for r in data["requirements"]}
        self.outline = data["outline"] or {}
        self.ontology = data.get("ontology")
        self.web = Affected(data["chains"]) if data["chains"] else None
        self.changed: dict[str, list[dict]] = {}
        for commit in data["commits"]:
            for path in commit["paths"]:
                self.changed.setdefault(path, []).append(commit)
        # Calls the chains found. They know the class of an object more
        # often than the index does: (path, name) -> [(user, sure)]
        self.calls: dict[tuple[str, str], list[tuple[dict, bool]]] = defaultdict(list)
        steps = data["chains"]["steps"] if data["chains"] else []
        for step in steps:
            if step.get("kind") == ENDPOINT or step["path"] not in self.files:
                continue
            for call in step["calls"]:
                to = steps[call["to"]]
                for line in [n for n, _ in call.get("sites", ())] or [call["line"]]:
                    self.calls[to["path"], to["name"]].append((
                        {"path": step["path"], "name": step["name"], "line": line,
                         "test": self.files[step["path"]]["kind"] == "test"}, call["way"] in SURE))

    def keys(self, path: str) -> list[str]:
        """The requirements a file was changed for, latest first."""
        return list(dict.fromkeys(c["req"] for c in self.changed.get(path, []) if c["req"]))

    def brief(self, key: str) -> dict:
        about = self.outline.get("requirements", {}).get(key, {})
        names = {c["id"]: c["name"] for c in self.outline.get("capabilities", [])}
        return {"name": self.requirements[key]["name"], "title": self.requirements[key]["title"],
                "goal": about.get("goal", ""), "capability": names.get(about.get("capability"), "")}

    def state(self, paths: list[str]) -> str | None:
        """How the program gets to any of these; None if not known."""
        if not self.outline:
            return None
        code = [f for p in paths if (f := self.files[p])["now"] and f["read"]
                and f["kind"] == "code"]
        for state, holds in (("on", "way"), ("alone", "alone"), ("off", "program")):
            if any(f[holds] for f in code):
                return state
        return "apart" if code else "unread" if self.unread(paths) else "nil"

    def unread(self, paths: list[str]) -> list[str]:
        """Those holding code whose users are not known."""
        return [p for p in paths if self.files[p]["unread"]]

    def users(self, uses: list[tuple[dict, str]]) -> dict[str, list[dict]]:
        """Users with what they use, one entry for each file they are in."""
        grouped: dict[tuple, dict] = {}
        for user, used in uses:
            entry = grouped.setdefault((user["test"], user["path"]), {
                "path": user["path"], "uses": set(),
                "requirements": [self.requirements[k]["name"] for k in self.keys(user["path"])]})
            entry["uses"].update([used] if used else [n for n in user["names"] if n])
        return {kind: [entry | {"uses": sorted(entry["uses"])}
                       for (test, _), entry in sorted(grouped.items()) if test == wanted]
                for kind, wanted in (("code", False), ("tests", True))}

    def certain(self, path: str, definition: dict) -> list[dict]:
        """What uses a definition, from other files."""
        return definition["users"] + [user for user, sure in self.calls.get((path, definition["name"]), ())
                                      if sure and user["path"] != path]

    def possible(self, path: str, name: str, known: Collection[str]) -> dict[str, list[dict]]:
        """What may use a definition, outside the files ``known`` to."""
        last, settled = name.rpartition(".")[2], set()
        for other, file in self.files.items():
            for d in file["defs"]:
                if d["name"].rpartition(".")[2] == last:
                    settled |= {(u["path"], u["line"]) for u in self.certain(other, d)}
                    settled |= {(other, line) for line in d["inside"]}
        for (other, called), calls in self.calls.items():
            if called.rpartition(".")[2] == last:
                settled |= {(u["path"], u["line"]) for u, sure in calls if sure}
        lines = defaultdict(set)
        for user, sure in self.calls.get((path, name), ()):
            if not sure:
                lines[user["path"]].add(user["line"])
        for other, found in (self.by_name(path, name, settled) if self.by_name else {}).items():
            lines[other].update(found)
        answer: dict[str, list[dict]] = {"code": [], "tests": []}
        for other in sorted(lines.keys() - set(known)):
            test = other in self.files and self.files[other]["kind"] == "test"
            answer["tests" if test else "code"].append({
                "path": other, "lines": sorted(lines[other]),
                "requirements": [self.requirements[k]["name"] for k in self.keys(other)]})
        return answer

    def table_names(self, name: str) -> list[str]:
        """Tables of that name; SQL may write the schema in front."""
        return [t for t in (self.data["chains"] or {"tables": ()})["tables"]
                if name.lower() in (t.lower(), t.lower().rpartition(".")[2])]

    def table(self, name: str) -> dict:
        found = self.web.table(name)
        return self._answer("table", **found | {"requirements": [
            self.brief(r["key"]) | {"changed": r["changed"], "sure": r["sure"]}
            for r in found["requirements"]]} | self._objects(name))

    def _objects(self, table: str) -> dict:
        """What the table means, in a project that says so."""
        return {} if self.ontology is None else {
            "objects": [_object(o) for o in ontology.of_table(self.ontology, table)]}

    def object(self, found: dict) -> dict:
        """A business object: its table, and the code using that."""
        name = found["table"]
        steps = self.data["chains"]["steps"] if name else []
        code: dict[tuple[str, str, int], dict] = {}
        for step in steps:
            if step.get("kind") == ENDPOINT:
                continue
            uses = [access for access in step["tables"] if access["table"] == name]
            if uses:
                entry = code.setdefault((step["path"], step["name"], step["line"]), {
                    "path": step["path"], "name": step["name"], "line": step["line"], "how": set(),
                    "requirements": [self.requirements[k]["name"] for k in step.get("reqs", ())]})
                entry["how"] |= {access["how"] for access in uses}
        return self._answer(
            "object", **_object(found), stored=found["stored"], problem=found["problem"],
            table=self.table(name) if name else None,
            code=[entry | {"how": in_order(entry["how"])} for _, entry in sorted(code.items())])

    def _endpoints(self, path: str, name: str = "") -> list[dict] | None:
        """What a change there may reach; None for a project without any."""
        if self.web is None:
            return None
        found = self.web.place(path, name)
        if path.endswith(".java"):
            # What only holds data is no step of its own, so ask for the
            # methods that name it. A class may name it for one of many.
            users = {(user["path"], user["name"]) for d in self.files[path]["defs"]
                     if not name or d["name"] == name or d["name"].startswith(f"{name}.")
                     for user in self.certain(path, d)
                     if not user["test"] and user["name"].rpartition(".")[2][:1].islower()}
            routes: dict[int, dict] = {}
            for entry in (*found, *(e for user in sorted(users) for e in self.web.place(*user))):
                old = routes.setdefault(entry["route"], entry)
                if old is not entry:
                    old["sure"] |= entry["sure"]
                    old["via"] = sorted({*old["via"], *entry["via"]})
            found = [entry for _, entry in sorted(routes.items())]
        return [{k: v for k, v in entry.items() if k not in ("route", "changed")} for entry in found]

    def _answer(self, kind: str, **more) -> dict:
        return {"kind": kind, "repo": self.data["repo"], "commit": self.data["commit"],
                "languages": self.data["languages"], **more, "incomplete": self.data.get("incomplete")}

    def file(self, path: str) -> dict:
        file = self.files[path]
        uses = [(u, d["name"]) for d in file["defs"] for u in self.certain(path, d)]
        return self._answer(
            "file", path=path, exists=file["now"], about=file["about"],
            state=self.state([path]) if file["kind"] == "code" and file["read"] else None,
            requirements=[self.brief(k) for k in self.keys(path)],
            unnamed_commits=sum(not c["req"] for c in self.changed.get(path, [])),
            analysed=file["read"], endpoints=self._endpoints(path),
            used_by=self.users(uses + [(u, "") for u in file["importers"]]))

    def definition(self, path: str, name: str) -> dict:
        file = self.files[path]
        found = next(d for d in file["defs"] if d["name"] == name)
        lines = {d["name"]: d for d in file["defs"]}
        inside = sorted({n for line in found["inside"] for n in lines
                         if lines[n]["line"] <= line <= lines[n]["end"] and n != name}
                        | {u["name"] for u, sure in self.calls.get((path, name), ())
                           if sure and u["path"] == path and u["name"] in lines and u["name"] != name})
        used_by = self.users([(u, name) for u in self.certain(path, found)])
        return self._answer(
            "definition", path=path, name=name, line=found["line"],
            state=self.state([path]) if file["kind"] == "code" and file["read"] else None,
            requirements=[self.brief(k) for k in found["reqs"]], same_file=inside,
            analysed=file["read"],
            endpoints=self._endpoints(path, name),
            used_by=used_by, maybe_used_by=self.possible(
                path, name, [u["path"] for users in used_by.values() for u in users]))

    def requirement(self, key: str) -> dict:
        own = {p for c in self.data["commits"] if c["req"] == key for p in c["paths"]}
        uses, files = [], []
        for path in sorted(own, key=lambda p: (self.files[p]["kind"] != "code", p)):
            file = self.files[path]
            wrote = [d for d in file["defs"] if key in d["reqs"]]
            names = {d["name"] for d in wrote}
            uses += [(u, d["name"]) for d in wrote for u in self.certain(path, d)
                     if u["path"] not in own]
            # An import of a shared file counts if it takes what this wrote.
            uses += [(u, "") for u in file["importers"] if u["path"] not in own
                     and (self.keys(path) == [key] or names & set(u["names"]))]
            files.append({"path": path, "kind": file["kind"], "exists": file["now"],
                          "analysed": file["read"], "wrote": [d["name"] for d in wrote]})
        stated = [(a, r) for a, about in self.outline.get("requirements", {}).items()
                  for r in about["relations"] if key in (a, r["to"])]
        related = [{"from": self.requirements[a]["name"], "to": self.requirements[r["to"]]["name"],
                    "why": r["why"]} for a, r in stated]
        related += [{"from": self.requirements[link["from"]]["name"],
                     "to": self.requirements[link["to"]]["name"], "why": "代码用到"}
                    for link in self.data["links"] if key in (link["from"], link["to"])
                    and (link["from"], link["to"]) not in {(a, r["to"]) for a, r in stated}]
        web = self.web and self.web.requirement(key)
        return self._answer("requirement", **self.brief(key), state=self.state(sorted(own)),
                            files=files, related=related, used_by=self.users(uses),
                            not_analysed=self.unread(sorted(own)),
                            endpoints=web and [{k: v for k, v in entry.items() if k != "route"}
                                               for entry in web["routes"]],
                            tables=web and [t | self._objects(t["name"]) for t in web["tables"]])


def _object(found: dict) -> dict:
    return {k: found[k] for k in ("type", "name", "label", "aliases")}


def not_enabled(paths: Iterable[str], languages: Collection[str]) -> list[str]:
    """Languages that would tell who uses these files."""
    return [name for name in (*SCRIPTS, "java") if name not in languages
            and any(path.endswith(EXTENSIONS[name]) for path in paths)]


def how_to_enable(names: list[str]) -> str:
    flags = " ".join(f"--language {name}" for name in names)
    return f"要分析 {'、'.join(EXTENSIONS[names[0]] if len(names) == 1 else [e for n in names for e in EXTENSIONS[n]])} " \
           f"文件，先装可选解析器，再加 {flags}，或写进 reqkb.json 的 languages（docs/use-in-your-project.md）。"


def _capped(lines: list[str]) -> list[str]:
    return lines[:_MOST] + ([f"  另有 {len(lines) - _MOST} 个，加 --json 看全部"]
                            if len(lines) > _MOST else [])


def _users(used_by: dict) -> list[str]:
    out = []
    for kind, title in (("code", "代码"), ("tests", "测试")):
        out.append(f"用到它的{title}：{len(used_by[kind])} 个文件")
        out += _capped([f"  {u['path']}"
                        + (f"（{'、'.join(u['uses'][:6])}{' 等' if len(u['uses']) > 6 else ''}）"
                           if u["uses"] else "")
                        + (f"  [{'、'.join(u['requirements'][:4])}]" if u["requirements"] else "")
                        for u in used_by[kind]])
    return out


def _maybe(found: dict) -> list[str]:
    out = []
    for kind, title in (("code", "代码"), ("tests", "测试")):
        if found[kind]:
            out.append(f"可能用到它的{title}：{len(found[kind])} 个文件")
            out += _capped([f"  {u['path']}:{'、'.join(map(str, u['lines'][:6]))}"
                            + (" 等" if len(u["lines"]) > 6 else "")
                            + (f"  [{'、'.join(u['requirements'][:4])}]" if u["requirements"] else "")
                            for u in found[kind]])
    return [*out, BY_NAME] if out else []


def _noun(found: list[dict]) -> str:
    return "接口" if all(e["kind"] == HTTP for e in found) else "起点"


def _endpoints(found: list[dict]) -> list[str]:
    return _capped([f"  {e['method']} {e['url']}"
                    + (f"（经过 {'、'.join(e['via'][:4])}{' 等' if len(e['via']) > 4 else ''}）"
                       if e.get("via") else f"（用到表 {'、'.join(e['tables'])}）"
                       if e.get("tables") else "")
                    + ("" if e["sure"] else "  [不一定走到]") for e in found])


def _of_requirement(answer: dict) -> list[str]:
    """Its endpoints and tables: what it changed, then what it is only
    on the way to."""
    noun = _noun(answer["endpoints"])
    out = []
    for found, shown, changed, passed in (
            (answer["endpoints"], _endpoints, f"改过的{noun}",
             f"没改过{noun}本身，但改过的函数会被这些{noun}走到"),
            (answer["tables"], _tables, "改过读写代码或模型的表", "没改过读写代码，只是改过的函数会走到的表")):
        for title, wanted in ((changed, True), (passed, False)):
            if own := [e for e in found if e["changed"] == wanted]:
                out += [f"{title}：{len(own)} 个", *shown(own)]
    return out or ["没有查到它涉及的接口、任务、命令和表。"]


def _tables(found: list[dict]) -> list[str]:
    return _capped([f"  {t['name']}{_means(t)}" + (f"（{words}）" if (words := "，".join(filter(None, [
        "改过模型" if t["model"] else "", in_words(t)]))) else "") for t in found])


def _means(table: dict) -> str:
    names = "、".join(o["label"] or o["name"] for o in table.get("objects", ()))
    return f"「{names}」" if names else ""


def _of_object(answer: dict) -> list[str]:
    out = [f"业务对象 {ontology.title(answer)}"
           + (f"，也叫 {'、'.join(answer['aliases'])}" if answer["aliases"] else "")]
    if not answer["table"]:
        return [*out, f"没有对上表：{answer['problem']}。",
                "所以不知道哪些代码用到它，不等于没有影响。请用文本搜索确认。"]
    table, *rest = _table(answer["table"])
    return [*out, "存在" + table, f"直接读写它的代码：{len(answer['code'])} 处",
            *_capped([f"  {c['path']}:{c['line']}  {c['name']}（{in_words(c | {'sure': True})}）"
                      + (f"  [{'、'.join(c['requirements'][:4])}]" if c["requirements"] else "")
                      for c in answer["code"]]), *rest]


def _table(answer: dict) -> list[str]:
    out = [f"表 {answer['name']}{_means(answer)}" + (f"（模型 {answer['model']}，{answer['path']}:{answer['line']}）"
                                    if answer["path"] else ""),
           f"读写它的{_noun(answer['routes'])}：{len(answer['routes'])} 个",
           *_capped([f"  {r['method']} {r['url']}  [{in_words(r)}]" for r in answer["routes"]])]
    for title, wanted in (("改过读写它的代码或模型的需求", True),
                          ("没改过这些代码，只是改过的函数会走到它的需求", False)):
        own = [r for r in answer["requirements"] if r["changed"] == wanted]
        out += [f"{title}：{len(own)} 条", *_capped([
            f"  {r['name']}  {r['goal'] or r['title']}" + ("" if r["sure"] else "  [不一定走到]")
            for r in own])]
    return out


def _requirements(found: list[dict], none: str) -> list[str]:
    if not found:
        return [none]
    return [f"为 {len(found)} 条需求改过：",
            *_capped([f"  {r['name']}  {r['goal'] or r['title']}"
                      + (f"（{r['capability']}）" if r["capability"] else "") for r in found])]


def render(answer: dict) -> str:
    kind = answer["kind"]
    if kind == "unclear":
        found = answer["candidates"]
        return "\n".join([f"有 {len(found)} 个都符合“{answer['query']}”，请写全：",
                          *_capped([f"  {c}" for c in found])] if found
                         else [f"没有找到“{answer['query']}”。可以查文件路径、函数名、需求编号、数据表名或业务对象名。"]) + "\n"
    if kind == "object":
        return "\n".join([*_of_object(answer), *([WEB_LIMIT] if answer["table"] else []), _seen(answer)]) + "\n"
    if kind == "table":
        return "\n".join([*_table(answer), WEB_LIMIT, _seen(answer)]) + "\n"
    state = [STATES[answer["state"]]] if answer["state"] else []
    if kind == "requirement":
        out = [f"{answer['name']}  {answer['title']}"]
        out += [f"要解决什么：{answer['goal']}（{answer['capability']}）"] if answer["goal"] else []
        out += state + [f"改了 {len(answer['files'])} 个文件："]
        out += _capped([f"  {f['path']}" + ("" if f["exists"] else "（现在已没有）")
                        + (f"：{'、'.join(f['wrote'][:6])}{' 等' if len(f['wrote']) > 6 else ''}"
                           if f["wrote"] and f["kind"] != "test" else "") for f in answer["files"]])
        if answer["related"]:
            out += ["有关的需求：", *_capped([f"  {r['from']} → {r['to']}：{r['why']}"
                                         for r in answer["related"]])]
        if answer["endpoints"] is not None:
            out += _of_requirement(answer)
        if missed := answer["not_analysed"]:
            out += [f"有 {len(missed)} 个代码文件没有分析调用关系，不知道谁在用它们：",
                    *_capped([f"  {path}" for path in missed])]
            out += _hint(answer)
            if not any(f["analysed"] for f in answer["files"]):
                return "\n".join([*out, UNREAD, _seen(answer)]) + "\n"
        out += ["再改它会波及它没改过的这些文件："]
    elif kind == "file":
        out = [answer["path"] + ("" if answer["exists"] else "（现在已没有）")]
        out += ([answer["about"]] if answer["about"] else []) + state
        out += _requirements(answer["requirements"], "没有写了需求编号的提交改过它。")
        if answer["unnamed_commits"]:
            out.append(f"另有 {answer['unnamed_commits']} 个改过它的提交没写需求编号。")
        if not answer["analysed"]:
            return "\n".join([*out, "没有分析这个文件的调用关系，不知道谁在用它。",
                              *([*_hint(answer), UNREAD] if answer["exists"] else []), _seen(answer)]) + "\n"
    else:
        out = [f"{answer['path']}:{answer['line']}  {answer['name']}", *state,
               *_requirements(answer["requirements"], "它现在的代码行都不是带编号的提交写的。")]
        if answer["same_file"]:
            out.append("同一文件里用到它的：" + "、".join(answer["same_file"][:_MOST]))
        if not answer["analysed"]:
            return "\n".join([*out, "没有分析它的调用关系，不知道谁在用它。", *_hint(answer), UNREAD,
                              _seen(answer)]) + "\n"
    out += _users(answer["used_by"])
    if kind == "definition":
        out += _maybe(answer["maybe_used_by"])
    if answer["endpoints"] is not None and kind != "requirement":
        out += [f"会受影响的{_noun(answer['endpoints'])}：{len(answer['endpoints'])} 个", *_endpoints(answer["endpoints"])]
    return "\n".join([*out, LIMIT, *([WEB_LIMIT] if answer["endpoints"] is not None else []),
                      _seen(answer)]) + "\n"


def _hint(answer: dict) -> list[str]:
    paths = answer["not_analysed"] if "not_analysed" in answer else [answer["path"]]
    names = not_enabled(paths, answer["languages"])
    return [how_to_enable(names)] if names else []


def _seen(answer: dict) -> str:
    also = f"同名的业务对象用 {'、'.join(answer['also'])} 查。\n" if answer.get("also") else ""
    if missed := answer.get("incomplete"):
        also += f"注意：{missed['text']}\n"
    return also + f"看的是提交 {answer['commit'][:7]}，还没提交的改动不算。"
