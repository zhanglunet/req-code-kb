"""The knowledge graph of open-source projects (/graph/), from the files that
tools/site_graph.py keeps in graph/. The browser loads one project at a time;
the index has what is searched and compared across all of them."""

import html
import json
import re
import shutil
from collections import Counter
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "graph"
# Not frameworks: how reqkb says that it found an entry without one.
NO_FRAMEWORK = {"", "自己判断路径", "package.json", "HTML"}


def load() -> list[dict]:
    names = [p["name"] for path in (ROOT.parent / "tools" / "selfeval" / "repos.json", DATA / "more.json")
             for p in json.loads(path.read_text(encoding="utf-8")) if p.get("graph", True)]
    projects = [json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
                for name in names if (DATA / f"{name}.json").exists()]
    for project in projects:
        # Business names that AI wrote for the tables: {table: [name, what it is]}
        path = DATA / "names" / f"{project['name']}.json"
        if path.exists():
            project["names"] = json.loads(path.read_text(encoding="utf-8"))
    return projects


def concept(table: list) -> str:
    """What tables of different projects are compared by: the model, else
    the name, without case, underscores and the plural."""
    key = re.sub(r"[^a-z0-9]", "", (table[1] or table[0]).lower())
    return key if key.endswith("ss") else key.removesuffix("s")


def index(projects: list[dict]) -> dict:
    libraries: dict[tuple, list] = {}
    # What each project is for: {project: [in a few words, a paragraph]}
    about = json.loads((DATA / "about.json").read_text(encoding="utf-8"))
    for number, project in enumerate(projects):
        for kind, name, version, path in project["libraries"]:
            libraries.setdefault((kind, name), []).append([number, version, path])
    return {
        "projects": [{key: p[key] for key in ("name", "url", "commit", "date", "languages", "license")} | {
            "counts": counts(p), "about": about.get(p["name"], ["", ""]),
            "frameworks": [name for name, _ in Counter(e[3] for e in p["entry"]).most_common()
                           if name not in NO_FRAMEWORK]} for p in projects],
        "entry": [[n, *e[:4], e[7]] for n, p in enumerate(projects) for e in p["entry"]],
        "table": [[n, t[0], t[1], concept(t), *p.get("names", {}).get(t[0], [])[:1]] for n, p in enumerate(projects) for t in p["table"]
                  if t[0] != "<dynamic>"],
        "library": [[*key, uses] for key, uses in sorted(libraries.items())],
    }


def counts(project: dict) -> dict:
    return {kind: len(project[kind]) for kind in ("entry", "code", "table", "requirement", "file")} | {
        "library": len(project["libraries"]), "relations": sum(map(len, project["edges"].values())),
        "unknown": len(project["unknown"])}


def build_graph(out_dir: Path, generated: str, render: Callable[..., str]) -> dict:
    out = out_dir / "graph"
    out.mkdir()
    projects = load()
    for project in projects:
        # Without the line breaks that are there for Git.
        (out / f"{project['name']}.json").write_text(_dump(project), encoding="utf-8")
    found = index(projects)
    (out / "index.json").write_text(_dump(found), encoding="utf-8")
    for name in ("graph.js", "layer-map.js", "graph.css"):
        shutil.copy(ROOT / "templates" / name, out_dir / "assets" / name)
    size = sum(p.stat().st_size for p in out.glob("*.json"))
    total = Counter()
    for p in found["projects"]:
        total.update(p["counts"])
    wiki_projects = {p.stem for p in (ROOT / "wiki").glob("*.json")} if (ROOT / "wiki").is_dir() else set()
    rows = "".join(
        f'<tr><td><a href="#/{html.escape(p["name"])}">{html.escape(p["name"])}</a>'
        + (f' · <a href="../wiki/{html.escape(p["name"])}/index.html">代码百科</a>' if p["name"] in wiki_projects else "")
        + f'<br><span class="muted">{html.escape(p["about"][0])}</span></td>'
        f'<td>{html.escape("、".join(p["frameworks"]))}</td>'
        + "".join(f'<td class="num">{p["counts"][k]:,}</td>' for k in ("entry", "code", "table", "requirement", "relations"))
        + f'<td><a href="{html.escape(p["url"])}/blob/{p["commit"]}/{html.escape(p["license"][1])}">'
        f'{html.escape(p["license"][0])}</a></td><td class="num">{p["date"]}</td></tr>' for p in found["projects"])
    (out / "index.html").write_text(render(
        "base.html", title="开源代码知识图谱",
        description=f"{len(projects)} 个开源项目的接口、函数、数据表、PR 和依赖库连成的图谱，可以按项目浏览，也可以跨项目查。",
        body_class="page-graph", root="../",
        content=render("graph.html", rows=rows, projects=str(len(projects)), megabytes=str(round(size / 1e6)),
                       **{k: f"{total[k]:,}" for k in ("entry", "code", "table", "requirement", "relations")}),
        generated=generated, mermaid='<script src="../assets/layer-map.js" defer></script><script src="../assets/graph.js" defer></script>'), encoding="utf-8")
    return {"projects": len(projects), **total}


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
