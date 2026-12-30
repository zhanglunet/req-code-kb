"""One call chain as a diagram, in the text format of Mermaid (docs/flow.md).

The diagram holds what the chain holds and nothing more: a way that is
not certain is dashed, a call that leads nowhere known has a box of its
own. What is left out to keep it readable is told in the notes.
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

from . import ontology
from .chain import EVENT, MENTION, MIDDLEWARE, OPERATIONS, SURE, WAYS, _leading, led_to, look_up, reach, request_text, spread
from .entries import KINDS, LABELS
from .interfaces import DYNAMIC
from .requests import ENDPOINT
from .sqltables import READ, SCHEMA, WRITE

START, STEP, TABLE, UNKNOWN, AHEAD, MORE = "start", "step", "table", "unknown", "ahead", "more"
DRAWN = "流程图"  # the section of a description that holds it
MOST = 40  # functions shown
_LISTED = 4  # unknown calls named in one box
_SHAPES = {START: ('(["', '"])'), STEP: ('["', '"]'), TABLE: ('[("', '")]'), UNKNOWN: ('{{"', '"}}'),
           AHEAD: ('[["', '"]]'), MORE: ('{{"', '"}}')}
_STYLES = {UNKNOWN: "fill:#fef3c7,stroke:#b45309,color:#78350f,stroke-dasharray:5 4",
           TABLE: "fill:#d9f2e6,stroke:#116149,color:#0b3d2e",
           START: "fill:#e8eefc,stroke:#1d4ed8,color:#1e3a8a"}
_NUMBERS = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


@dataclass
class Node:
    kind: str
    lines: list[str]


@dataclass
class Edge:
    sure: bool
    texts: dict[str, bool] = field(default_factory=dict)  # ways, or what is done to a table: whether certain


@dataclass
class Graph:
    nodes: dict[str, Node]
    edges: dict[tuple[str, str], Edge]
    notes: list[str]

    def link(self, one: str, other: str, sure: bool, *texts: str) -> None:
        edge = self.edges.setdefault((one, other), Edge(False))
        edge.sure |= sure
        for text in filter(None, texts):
            edge.texts[text] = edge.texts.get(text, False) or sure


def title(route: dict) -> str:
    """How to ask for this starting point."""
    return f"{route['method']} {route['url']}"


def place(one: dict) -> str:
    return f"{one['path']}:{one['line']}"


def starts(data: dict, query: str) -> list[dict]:
    """The starting points a question names, by address, by name, by where
    they are declared, or as ``named`` has it."""
    if there := [r for r in data["routes"] if place(r) == query]:
        return there
    if m := re.fullmatch(r"(.+)（(.+?):(\d+)）", query):
        same = [r for r in data["routes"] if title(r) == m[1] and r["path"] == m[2]]
        # The declaration may have moved within its file.
        return [r for r in same if r["line"] == int(m[3])] or same
    answer = look_up(data, query)
    return answer["routes"] if answer["kind"] == "routes" else []


def named(data: dict, route: dict) -> str:
    """The title, with the place where others share it."""
    return title(route) if len(starts(data, title(route))) == 1 else f"{title(route)}（{place(route)}）"


def _shown_place(one: dict) -> str:
    """Short enough for a box: a file of Java can be ten folders down."""
    parts = one["path"].split("/")
    path = one["path"] if len(one["path"]) <= 44 or len(parts) < 3 else "…/" + "/".join(parts[-2:])
    return f"{path}:{one['line']}"


def ahead_of(data: dict, route: dict) -> set[int]:
    """The steps that only the middleware leads to, which is the same
    for every endpoint."""
    first = [a["to"] for a in route["around"] if a["way"] == MIDDLEWARE]
    rest = [route["handler"]] * (route["handler"] is not None) + [
        a["to"] for a in route["around"] if a["way"] != MIDDLEWARE]
    return {*spread(data, first)} - {*spread(data, rest)}


def graph(data: dict, route: dict, *, middleware: bool = False, most: int = MOST) -> Graph:
    """The functions of a chain that lead to a table or to something unknown."""
    found, leading = reach(data, route), _leading(data)
    ahead = set() if middleware else ahead_of(data, route)
    near = _distances(data, route, ahead)
    # Those nearest to the start, not those found first.
    wanted = sorted((at for at in found if at not in ahead and at in leading), key=near.__getitem__)
    shown, cut = {*wanted[:most]}, wanted[most:]
    drawn = Graph({"start": _start(route)}, {}, _notes(data, found, ahead, leading))
    first = "start"
    before = [a for a in route["around"] if a["way"] == MIDDLEWARE and not middleware]
    if before:
        first = "ahead"
        drawn.nodes[first] = Node(AHEAD, _ahead(data, before))
        drawn.link("start", first, True)
    for at in wanted[:most]:
        drawn.nodes[f"s{at}"] = Node(STEP, [data["steps"][at]["name"], _shown_place(data["steps"][at])])
    if route["handler"] in shown:
        drawn.link(first, f"s{route['handler']}", True)
    for item in route["around"]:
        if item not in before and item["to"] in shown:
            drawn.link("start", f"s{item['to']}", item["way"] in SURE, _way(item))
    for at in wanted[:most]:
        step, way = data["steps"][at], found[at]
        for call in step["calls"]:
            if call["to"] in shown:
                drawn.link(f"s{at}", f"s{call['to']}", way.sure and led_to(call, way.skipped) is not None, _way(call))
        for access in _uses(step):
            drawn.link(f"s{at}", _to_table(drawn, data, access["table"]), way.runs(access), access["how"])
        if lost := _lost(step):
            drawn.nodes[f"u{at}"] = Node(UNKNOWN, lost)
            drawn.link(f"s{at}", f"u{at}", False)
    _unknown_start(drawn, route)
    if cut:
        names = [data["steps"][at]["name"] for at in cut]
        tables = sorted({access["table"] for at in cut for access in data["steps"][at]["tables"]})
        drawn.nodes["more"] = Node(MORE, [f"还有 {len(cut)} 个函数没有画出", *(
            [f"它们会用到：{_clean('、'.join(tables))}"] if tables else [])])
        drawn.link("start", "more", False)
        drawn.notes.append(f"函数太多，只画了离起点最近的 {len(shown)} 个。没有画出的：{_some(names)}。")
    return drawn


@dataclass
class Told:
    """A step in the words of a description, and the lines it stands on:
    none if they do not hold."""

    text: str
    places: list[tuple[str, int, int]]


def story(data: dict, route: dict, told: list[Told], names: dict[str, str] | None = None) -> Graph:
    """The steps of a description one after another, as it tells them.
    What each does to tables, and what is not known, is from the chain:
    it belongs to the step whose lines are the nearest in the function,
    or else in the one that calls it."""
    found, ahead = reach(data, route), ahead_of(data, route)
    drawn = Graph({"start": _start(route)}, {}, [])
    last = "start"
    before = [a for a in route["around"] if a["way"] == MIDDLEWARE]
    if before:
        last = "ahead"
        drawn.nodes[last] = Node(AHEAD, [f"每次都先经过的公共步骤（{len(before)} 个中间件）"])
        drawn.link("start", last, True)
        if done := _done_ahead(data, before):
            drawn.notes.append(f"公共步骤里，{'；'.join(done)}。")
    cited: dict[int, list[tuple[int, int, str]]] = defaultdict(list)  # step -> lines and box
    for number, one in enumerate(told, 1):
        key = f"n{number}"
        if not one.places:
            drawn.nodes[key] = Node(UNKNOWN, [f"第 {number} 步的出处对不上，没有写出来"])
            drawn.link(last, key, False)
            last = key
            continue
        sure = False
        for path, first, end in one.places:
            for at, way in found.items():
                step = data["steps"][at]
                if step["path"] == path and step["line"] <= end and first <= step["end"]:
                    cited[at].append((first, end, key))
                    sure |= way.sure and not _ruled_out(step, first, end, way.skipped)
        path, first, _ = one.places[0]
        drawn.nodes[key] = Node(STEP, [numbered(number, one.text), _shown_place({"path": path, "line": first})])
        drawn.link(last, key, sure)
        last = key

    def owner(at: int | None, line: int) -> str:
        while at is not None:
            if at in cited:
                return min(cited[at], key=lambda c: max(c[0] - line, line - c[1], 0))[2]
            before_it = found[at].before
            if before_it is not None:
                line = next(c["line"] for c in data["steps"][before_it]["calls"] if c["to"] == at)
            at = before_it
        return "start"

    for at, way in found.items():
        if at in ahead:
            continue
        step = data["steps"][at]
        for access in _uses(step):
            drawn.link(owner(at, access["line"]), _to_table(drawn, data, access["table"], names),
                       way.runs(access), access["how"])
        if lost := _lost(step):
            line = min(item["line"] for item in [*(u for u in step["unknown"] if not u["common"]),
                                                 *step.get("unmatched", ())])
            drawn.nodes[f"u{at}"] = Node(UNKNOWN, [*lost, _shown_place(step)])
            drawn.link(owner(at, line), f"u{at}", False)
    _unknown_start(drawn, route)
    drawn.notes += _notes(data, found, ahead, None)
    return drawn


def _start(route: dict) -> Node:
    return Node(START, [f"{KINDS[route['kind']]} {_url(route)}", *([route["trigger"]] if route["trigger"] else [])])


def _unknown_start(drawn: Graph, route: dict) -> None:
    if route["unknown"]:
        drawn.nodes["u"] = Node(UNKNOWN, [_clean(text) for text in route["unknown"]])
        drawn.link("start", "u", False)


def _ruled_out(step: dict, first: int, end: int, skipped: frozenset[int]) -> bool:
    """Whether all that these lines call or do to tables is kept from
    running by the arguments given."""
    does = {line for a in step["tables"] for line in a.get("lines", (a["line"],))} \
        | {line for c in step["calls"] for line in (c["line"], *(site[0] for site in c.get("sites", ())))}
    does = {line for line in does if first <= line <= end}
    return bool(does) and does <= skipped


def _uses(step: dict) -> list[dict]:
    """Always in the same order: that within a line can vary from run to run."""
    return sorted(step["tables"], key=lambda a: (a["line"], a["table"], a["how"]))


def _to_table(drawn: Graph, data: dict, table: str, names: dict[str, str] | None = None) -> str:
    key = f"t{[*data['tables']].index(table)}"
    drawn.nodes.setdefault(key, Node(UNKNOWN if DYNAMIC in table else TABLE, _table(data, table, names)))
    return key


def _distances(data: dict, route: dict, without: set[int]) -> dict[int, int]:
    starts = [route["handler"]] * (route["handler"] is not None) + [a["to"] for a in route["around"]]
    near = {at: 0 for at in starts if at not in without}
    waiting = deque(near)
    while waiting:
        at = waiting.popleft()
        for call in data["steps"][at]["calls"]:
            if call["to"] not in near and call["to"] not in without:
                near[call["to"]] = near[at] + 1
                waiting.append(call["to"])
    return near


def _way(call: dict) -> str:
    event = call.get("event", "")
    return f"{event}时" if event and call["way"] == EVENT else WAYS[call["way"]]


def _url(route: dict) -> str:
    # The kind is said in front, so its label need not be.
    return _clean(route["url"] if route["method"] in LABELS.values() else title(route))


def _clean(text: str) -> str:
    return " ".join(text.replace(DYNAMIC, "〈运行时确定〉").split())


def _table(data: dict, name: str, names: dict[str, str] | None) -> list[str]:
    said = (names or {}).get(name) or "、".join(
        o["label"] or o["name"] for o in ontology.of_table(data.get("ontology"), name))
    return [said, _clean(name)] if said else [_clean(name)]


def _lost(step: dict) -> list[str]:
    calls = [f"{_short(item['what'])}（第 {item['line']} 行）" for item in step["unknown"] if not item["common"]]
    sent = [f"{_short(request_text(r))}（第 {r['line']} 行，{r['why']}）" for r in step.get("unmatched", ())]
    return [line for head, items in (("查不到去向", calls), ("请求没有对上接口", sent)) if items
            for line in (head, *items[:_LISTED], *([f"等 {len(items)} 处"] if len(items) > _LISTED else []))]


def _short(text: str, most: int = 60) -> str:
    text = _clean(text)
    return text if len(text) <= most else text[:most - 1] + "…"


def _some(names: list[str], most: int = 10) -> str:
    return "、".join(names[:most]) + (f" 等 {len(names)} 个" if len(names) > most else "")


def _ahead(data: dict, before: list[dict]) -> list[str]:
    names = [data["steps"][a["to"]]["name"] for a in before]
    return ["每次都先经过的中间件", *names[:6], *([f"等 {len(names)} 个"] if len(names) > 6 else []),
            *_done_ahead(data, before)]


def _done_ahead(data: dict, before: list[dict]) -> list[str]:
    """What the middleware does to tables, and what is not known of it."""
    done: dict[str, dict[str, bool]] = defaultdict(dict)
    lost = 0
    for at, way in spread(data, [a["to"] for a in before]).items():
        lost += sum(not item["common"] for item in data["steps"][at]["unknown"])
        for access in data["steps"][at]["tables"]:
            by, table = done[access["how"]], _table(data, access["table"], None)[0]
            by[table] = by.get(table, False) or way.runs(access)
    for table in {*done[READ], *done[WRITE], *done[SCHEMA]}:
        done[MENTION].pop(table, None)
    return [f"{'' if sure else '可能'}{OPERATIONS[how]}：{'、'.join(tables)}"
            for how in (READ, WRITE, SCHEMA, MENTION) for sure in (True, False)
            if (tables := sorted(t for t, s in done[how].items() if s == sure))] + (
        [f"有 {lost} 处查不到去向"] if lost else [])


def _notes(data: dict, found: dict, ahead: set[int], leading: set[int] | None) -> list[str]:
    own = [at for at in found if at not in ahead]
    notes = []
    if leading is not None and (quiet := [data["steps"][at]["name"] for at in own if at not in leading]):
        notes.append(f"另外用到 {len(quiet)} 个不碰数据表的函数，没有画出：{_some(quiet)}。")
    if common := sum(item["common"] for at in own for item in data["steps"][at]["unknown"]):
        notes.append(f"另有 {common} 处查不到去向的调用，像是字典、列表等自带的方法，没有画出。")
    if missed := data.get("incomplete"):
        notes.append(missed["text"])
    return notes


# --- in the format of Mermaid ---------------------------------------------------

_WIDE = {ord(c): ord(c) + 0xFEE0 for c in "#\"<>&`;"}


def escape(text: str) -> str:
    """Text that no reader of Mermaid takes for more than text. The signs
    it knows are written wide: not every reader, such as the whiteboard of
    Feishu, knows its codes for them (#60; for <)."""
    return text.translate(_WIDE)


def flowchart(drawn: Graph) -> str:
    out = ["flowchart TD"]
    for key, node in drawn.nodes.items():
        left, right = _SHAPES[node.kind]
        out.append(f"  {key}{left}{'<br/>'.join(map(escape, node.lines))}{right}")
    for (one, other), edge in drawn.edges.items():
        text = _edge_text(edge)
        arrow = "-->" if edge.sure else "-.->"
        out.append(f"  {one} {arrow}" + (f'|"{escape(text)}"|' if text else "") + f" {other}")
    for kind, style in _STYLES.items():
        if keys := [key for key, node in drawn.nodes.items() if node.kind in (kind, *([MORE] * (kind == UNKNOWN)))]:
            out += [f"  classDef {kind}Box {style}", f"  class {','.join(keys)} {kind}Box"]
    return "\n".join(out) + "\n"


def _edge_text(edge: Edge) -> str:
    """The line is solid when one use is certain: the others then say
    that they are not."""
    done = [how for how in (READ, WRITE, SCHEMA, MENTION) if how in edge.texts]
    return "、".join(("可能" if edge.sure and not edge.texts[how] else "") + OPERATIONS[how]
                    for how in done if how != MENTION or len(done) == 1) if done else "，".join(edge.texts)


def sequence(data: dict, route: dict, *, middleware: bool = False, most: int = MOST) -> tuple[str, list[str]]:
    """The same as who calls whom, in the order of the source. A
    function called again is opened again only if more of it is certain
    to run than the times before."""
    found, leading = reach(data, route), _leading(data)
    ahead = set() if middleware else ahead_of(data, route)
    people: dict[str, str] = {}
    out: list[str] = []
    drawn: dict[int, list[tuple[bool, frozenset[int]]]] = {}
    cut: dict[str, None] = {}

    def who(at: int) -> str:
        step = data["steps"][at]
        owner = "后端接口" if step.get("kind") == ENDPOINT else step["name"].rpartition(".")[0]
        lines = [owner, step["path"]] if owner else [step["path"]]
        return people.setdefault("<br/>".join(map(escape, lines)), f"p{len(people)}")

    def say(one: str, other: str, sure: bool, text: str) -> None:
        out.append(f"  {one}{'->>' if sure else '-->>'}{other}: {escape(text)}" + ("" if sure else "（不一定走到）"))

    def walk(origin: str, at: int, sure: bool, text: str, skipped: frozenset[int] = frozenset()) -> None:
        step, me = data["steps"][at], who(at)
        if at not in drawn and len(drawn) >= most:
            cut[step["name"]] = None
            return
        say(origin, me, sure, f"{step['name']}{text}")
        if any(was >= sure and less <= skipped for was, less in drawn.get(at, ())):
            return
        drawn.setdefault(at, []).append((sure, skipped))
        # Each line that does it, also those that do it again.
        does = [(line, 0, a | {"line": line, "lines": [line]}) for a in _uses(step)
                for line in a.get("lines", (a["line"],))]
        does += [(site[0], 1, c | {"line": site[0], "sites": [site]}) for c in step["calls"] if c["to"] in leading
                 for site in c.get("sites", [[c["line"], []]])]
        does += [(u["line"], 2, u) for u in step["unknown"] if not u["common"]]
        does += [(r["line"], 3, r) for r in step.get("unmatched", ())]
        for line, kind, one in sorted(does, key=lambda item: item[:2]):
            if kind == 0:
                name = "".join(_table(data, one["table"], None)[:1])
                said = f"{OPERATIONS[one['how']]} {name}" + (f"（{one['table']}）" if name != _clean(one["table"]) else "")
                say(me, "db", sure and line not in skipped, f"{said}（第 {line} 行）")
            elif kind == 1:
                way = _way(one)
                skips = led_to(one, skipped) if sure else None
                walk(me, one["to"], skips is not None, f"（第 {line} 行{'，' + way if way else ''}）",
                     skips or frozenset())
            elif kind == 2:
                out.append(f"  {me}--xlost: {escape(_short(one['what']))}（第 {line} 行，查不到去向）")
            else:
                out.append(f"  {me}--xlost: {escape(_short(request_text(one)))}（第 {line} 行，{escape(one['why'])}）")

    before = [a for a in route["around"] if a["way"] == MIDDLEWARE and not middleware]
    if before:
        out.append(f"  Note over start: {'<br/>'.join(map(escape, _ahead(data, before)))}")
    for item in route["around"]:
        if item not in before and item["to"] not in ahead:
            way = _way(item)
            walk("start", item["to"], item["way"] in SURE, f"（{way}）" if way else "")
    if route["handler"] is not None:
        walk("start", route["handler"], True, "")
    out += [f"  start--xlost: {escape(_clean(text))}" for text in route["unknown"]]
    notes = _notes(data, found, ahead, leading)
    if cut:
        out.append(f"  start--xlost: 还有 {len(cut)} 个函数没有画出")
        notes.append(f"函数太多，只画了 {len(drawn)} 个。没有画出的：{_some([*cut])}。")
    used = "\n".join(out)
    head = ["sequenceDiagram", f"  participant start as {escape(KINDS[route['kind']] + ' ' + _url(route))}",
            *(f"  participant {key} as {label}" for label, key in people.items()),
            *(["  participant db as 数据库"] if ">>db:" in used else []),
            *(["  participant lost as 没有查清"] if "--xlost:" in used else [])]
    return "\n".join([*head, *out]) + "\n", notes


CHAIN, ORDER, STORY = "chain", "order", "story"  # what a diagram shows
_LEGENDS = {
    CHAIN: "实线是确定会走到的，虚线是不一定走到的。黄色的框没有查清，绿色的是数据表。条件和分支没有画出。",
    ORDER: "实线是确定会走到的，虚线是不一定走到的。从上到下按源码里的行号排，不等于每次运行的先后。再次调用的函数，只在确定会走到更多内容时再展开一次。条件和分支没有画出。",
    STORY: "步骤和先后来自下面的说明，读写哪些表来自调用链。"
           "实线是确定会走到的，虚线是不一定走到的。黄色的框没有查清，绿色的是数据表。条件写在步骤的话里，没有画成分支。"}


def numbered(number: int, text: str) -> str:
    return (_NUMBERS[number - 1] if number <= len(_NUMBERS) else f"({number})") + " " + text


def document(data: dict, route: dict, drawing: str, notes: list[str], shows: str = CHAIN) -> str:
    """The diagram with what is to be known about it, as Markdown."""
    return f"# {_clean(title(route))}\n\n{_drawn(data, route, drawing, notes, shows)}"


def _drawn(data: dict, route: dict, drawing: str, notes: list[str], shows: str) -> str:
    return "\n".join([
        f"由 reqkb 从源码画出，提交 `{data['commit'][:12]}`，声明在 `{place(route)}`。{_LEGENDS[shows]}", "",
        "```mermaid", drawing.rstrip(), "```", "", *(f"- {note}" for note in notes), *([""] if notes else [])])


def with_description(text: str, data: dict, route: dict, drawing: str, notes: list[str]) -> str:
    """The description with the diagram in front of its first section, in
    place of an older one."""
    section = f"## {DRAWN}\n\n{_drawn(data, route, drawing, notes, STORY)}".rstrip() + "\n\n"
    old = re.search(rf"^## {DRAWN}[ \t]*\n.*?(?=^#{{1,2}} |\Z)", text, re.S | re.M)
    if old:
        return text[:old.start()] + section + text[old.end():]
    first = re.search(r"^## ", text, re.M)
    at = first.start() if first else len(text)
    return text[:at].rstrip() + "\n\n" + section + text[at:]
