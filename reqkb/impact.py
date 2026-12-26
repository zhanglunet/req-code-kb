"""One question to a trace, answered as text or JSON: what a file or
function was changed for and who uses it, or what a requirement wrote."""

from __future__ import annotations

from .atoms import SnapshotError
from .trace import key_of

STATES = {"on": "接进了程序", "alone": "只能单独运行", "off": "写好了，但程序没用到",
          "apart": "代码在程序包外面，不知道怎么运行", "nil": "不含程序代码"}
LIMIT = "只列能确定的调用和导入，主要支持 Python。按名字动态调用的看不出来，实际波及面可能更大。"
_MOST = 20  # shown per list


def look_up(data: dict, query: str) -> dict:
    """The answer, or under ``candidates`` what else was meant."""
    view = _View(data)
    query = query.strip().removeprefix("./")
    if (key := _key(query)) in view.requirements:
        return view.requirement(key)
    if query in data["files"]:
        return view.file(query)
    path, _, name = query.rpartition(":")
    ends = [p for p in data["files"] if p.endswith("/" + query)]
    known = [(p, d["name"]) for p, f in data["files"].items() for d in f["defs"]
             if not path or p == path or p.endswith("/" + path)]
    called = [(p, n) for p, n in known if n == name] \
        or [(p, n) for p, n in known if n.endswith("." + name)]
    if len(ends) + len(called) == 1:
        return view.file(ends[0]) if ends else view.definition(*called[0])
    return {"kind": "unclear", "query": query,
            "candidates": [*ends, *(f"{p}:{n}" for p, n in called)]}


def _key(query: str) -> str | None:
    try:
        return key_of(query)
    except SnapshotError:
        return None


class _View:
    def __init__(self, data: dict) -> None:
        self.data, self.files = data, data["files"]
        self.requirements = {r["key"]: r for r in data["requirements"]}
        self.outline = data["outline"] or {}
        self.changed: dict[str, list[dict]] = {}
        for commit in data["commits"]:
            for path in commit["paths"]:
                self.changed.setdefault(path, []).append(commit)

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
        return "apart" if code else "nil"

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

    def _answer(self, kind: str, **more) -> dict:
        return {"kind": kind, "repo": self.data["repo"], "commit": self.data["commit"], **more}

    def file(self, path: str) -> dict:
        file = self.files[path]
        uses = [(u, d["name"]) for d in file["defs"] for u in d["users"]]
        return self._answer(
            "file", path=path, exists=file["now"], about=file["about"],
            state=self.state([path]) if file["kind"] == "code" and file["read"] else None,
            requirements=[self.brief(k) for k in self.keys(path)],
            unnamed_commits=sum(not c["req"] for c in self.changed.get(path, [])),
            analysed=file["read"],
            used_by=self.users(uses + [(u, "") for u in file["importers"]]))

    def definition(self, path: str, name: str) -> dict:
        file = self.files[path]
        found = next(d for d in file["defs"] if d["name"] == name)
        lines = {d["name"]: d for d in file["defs"]}
        inside = sorted({n for line in found["inside"] for n in lines
                         if lines[n]["line"] <= line <= lines[n]["end"] and n != name})
        return self._answer(
            "definition", path=path, name=name, line=found["line"],
            state=self.state([path]) if file["kind"] == "code" else None,
            requirements=[self.brief(k) for k in found["reqs"]], same_file=inside,
            used_by=self.users([(u, name) for u in found["users"]]))

    def requirement(self, key: str) -> dict:
        own = {p for c in self.data["commits"] if c["req"] == key for p in c["paths"]}
        uses, files = [], []
        for path in sorted(own, key=lambda p: (self.files[p]["kind"] != "code", p)):
            file = self.files[path]
            wrote = [d for d in file["defs"] if key in d["reqs"]]
            names = {d["name"] for d in wrote}
            uses += [(u, d["name"]) for d in wrote for u in d["users"] if u["path"] not in own]
            # An import of a shared file counts if it takes what this wrote.
            uses += [(u, "") for u in file["importers"] if u["path"] not in own
                     and (self.keys(path) == [key] or names & set(u["names"]))]
            files.append({"path": path, "kind": file["kind"], "exists": file["now"],
                          "wrote": [d["name"] for d in wrote]})
        stated = [(a, r) for a, about in self.outline.get("requirements", {}).items()
                  for r in about["relations"] if key in (a, r["to"])]
        related = [{"from": self.requirements[a]["name"], "to": self.requirements[r["to"]]["name"],
                    "why": r["why"]} for a, r in stated]
        related += [{"from": self.requirements[link["from"]]["name"],
                     "to": self.requirements[link["to"]]["name"], "why": "代码用到"}
                    for link in self.data["links"] if key in (link["from"], link["to"])
                    and (link["from"], link["to"]) not in {(a, r["to"]) for a, r in stated}]
        return self._answer("requirement", **self.brief(key), state=self.state(sorted(own)),
                            files=files, related=related, used_by=self.users(uses))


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
                         else [f"没有找到“{answer['query']}”。可以查文件路径、函数名或需求编号。"]) + "\n"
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
        out += ["再改它会波及它没改过的这些文件："]
    elif kind == "file":
        out = [answer["path"] + ("" if answer["exists"] else "（现在已没有）")]
        out += ([answer["about"]] if answer["about"] else []) + state
        out += _requirements(answer["requirements"], "没有写了需求编号的提交改过它。")
        if answer["unnamed_commits"]:
            out.append(f"另有 {answer['unnamed_commits']} 个改过它的提交没写需求编号。")
        if not answer["analysed"]:
            return "\n".join([*out, "没有分析这个文件的调用关系，不知道谁在用它。",
                              _seen(answer)]) + "\n"
    else:
        out = [f"{answer['path']}:{answer['line']}  {answer['name']}", *state,
               *_requirements(answer["requirements"], "它现在的代码行都不是带编号的提交写的。")]
        if answer["same_file"]:
            out.append("同一文件里用到它的：" + "、".join(answer["same_file"][:_MOST]))
    return "\n".join([*out, *_users(answer["used_by"]), LIMIT, _seen(answer)]) + "\n"


def _seen(answer: dict) -> str:
    return f"看的是提交 {answer['commit'][:7]}，还没提交的改动不算。"
