"""The map of business objects on the homepage: requirements, objects, tables
and pages of the demo project microblog, a layer each.

Which page uses which table and which requirement changed the code of which
table are read from the stored output of reqkb (demo/microblog/answers.json).
The plain-words names are in demo/microblog/objects.json, written by a person."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEMO = ROOT / "demo" / "microblog"


def load() -> dict:
    answers = json.loads((DEMO / "answers.json").read_text(encoding="utf-8"))
    words = json.loads((DEMO / "objects.json").read_text(encoding="utf-8"))
    goals = {name.upper(): one["goal"] for name, one in json.loads(
        (DEMO / "outline.json").read_text(encoding="utf-8"))["requirements"].items()}
    kept = {one["table"]: one["label"] for one in words["objects"]}

    # "  GET /  → post（读、写），user（读）"
    uses = {}
    for line in answers["overview"].splitlines():
        if match := re.match(r"  (.+?)  → (.+)", line):
            uses[match[1]] = re.findall(r"(\w+)（", match[2])
    pages = []
    for page in words["pages"]:
        tables = {table for entry in page["entries"] for table in uses.pop(entry)}
        pages.append(page | {"tables": [table for table in kept if table in tables]})
    if missing := [entry for entry, tables in uses.items() if set(tables) & set(kept)]:
        raise ValueError(f"objects.json 的 pages 里没有：{missing}")

    changed: dict[str, list[str]] = {}
    for item in answers["items"]:
        if item["kind"] == "table" and item["name"] in kept:
            part = item["impact"]["text"].partition("改过读写它的代码或模型的需求")[2].partition("\n没改过")[0]
            for name in re.findall(r"^  (CHAPTER \d+)  ", part, re.M):
                changed.setdefault(name, []).append(item["name"])
    if set(changed) != set(words["requirements"]):
        raise ValueError(f"objects.json 的 requirements 对不上：{set(changed) ^ set(words['requirements'])}")
    return {
        "objects": words["objects"],
        "requirements": [{"name": name, "label": label, "goal": goals[name], "tables": changed[name]}
                         for name, label in words["requirements"].items()],
        "pages": pages,
    }


def object_map_html() -> str:
    data = json.dumps(load(), ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return (
        '<div class="omap" id="object-map">'
        '<div class="omap-view"><div class="omap-bar"><div class="omap-modes" role="group" aria-label="怎么看">'
        '<button type="button" data-mode="3d" aria-pressed="true">三维</button>'
        '<button type="button" data-mode="flat" aria-pressed="false">平面</button></div>'
        '<p class="omap-tip"><span>左右拖动可以旋转。</span>点一个名称，只看和它相连的部分；点空白处看全部。</p></div>'
        '<div class="omap-stage"><svg aria-hidden="true"></svg></div></div>'
        '<div class="omap-about" aria-live="polite"></div>'
        "<noscript><p>这张图要打开浏览器的 JavaScript 才能显示。</p></noscript>"
        f'<script type="application/json" id="object-map-data">{data}</script></div>')
