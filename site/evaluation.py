"""The page of scores (evaluation/): how much of 14 open-source projects reqkb
finds, how much of what it says is not confirmed, and what each round of
improvements changed.

Everything is read from tools/selfeval/ when the site is built, so the page
always shows the scores of its own commit.
"""
import html
import json
import sys
from pathlib import Path

SELFEVAL = Path(__file__).resolve().parent.parent / "tools" / "selfeval"
sys.path.insert(0, str(SELFEVAL))

from history import scores  # noqa: E402

REPO_URL = "https://github.com/zhanglunet/req-code-kb"
KINDS = {"routes": ("接口", "found"), "tables": ("数据表", "sure"), "calls": ("函数调用", "sure")}


def load() -> tuple[list[dict], dict, list[dict]]:
    """The projects, their scores now, and the rounds. Scores that belong to
    no round yet come last, as a round of their own."""
    def read(name: str):
        return json.loads((SELFEVAL / name).read_text(encoding="utf-8"))
    now, rounds = scores(read("results.json")), read("history.json")
    if rounds[-1]["scores"] != now:
        rounds.append({"name": "最新", "date": "", "prs": [], "scores": now,
                       "note": "上一轮之后的改动，还没有记成一轮。"})
    return [p for p in read("repos.json") if p["name"] in now], now, rounds


def rate(found: dict, kind: str) -> float | None:
    """The share of what a project really does that is found for certain."""
    count = found.get(kind)
    return 100 * count[KINDS[kind][1]] / count["real"] if count and count["real"] else None


def percent(value: float) -> str:
    """99.97 is not 100%."""
    return "100%" if value == 100 else f"{min(value, 99.9):.1f}%"


def _table(head: tuple, rows: list[tuple], cls: str = "") -> str:
    return (f'<div class="table-wrap {cls}"><table><thead><tr>' + "".join(f"<th>{c}</th>" for c in head)
            + "</tr></thead><tbody>" + "".join(
                "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
            + "</tbody></table></div>")


def _link(project: dict) -> str:
    held = ' <span class="tag t-req">只打分</span>' if project["use"] == "held-out" else ""
    return f'<a href="{html.escape(project["url"])}">{html.escape(project["name"])}</a>{held}'


NONE = '<span class="muted">没有评</span>'


def _meter(value: float | None, title: str = "") -> str:
    if value is None:
        return NONE
    return (f'<span class="meter" title="{title}"><span style="width:{value:.1f}%"></span></span>'
            f'<span class="meter-n">{percent(value)}</span>')


def _found(projects: list[dict], now: dict) -> str:
    rows = []
    for project in projects:
        found = now[project["name"]]
        routes, tables, calls = (found.get(kind) for kind in KINDS)
        rows.append((
            _link(project),
            _meter(rate(found, "routes"), f'{routes["found"]} / {routes["real"]}') if routes else NONE,
            _meter(rate(found, "tables"), f'{tables["sure"]} / {tables["real"]}') if tables else NONE,
            f'{100 * tables["maybe"] / tables["real"]:.1f}%' if tables else "",
            f'{100 * tables["missed"] / tables["real"]:.1f}%' if tables else "",
            _meter(rate(found, "calls"), f'{calls["sure"]} / {calls["real"]}') if calls else NONE))
    return ('<section><h2 id="found">找到了多少</h2>'
            '<p class="sub">项目真正有的接口、真正读写的表、真正发生的函数调用，reqkb 找到的比例。</p>'
            + _table(("项目", "接口", "数据表：确定", "可能", "漏掉", "函数调用"), rows, "num")
            + '<p class="sub after">“可能”是 reqkb 列出来了，但标着不一定走到。'
            '标“只打分”的项目不拿来找问题，用来看改进对没见过的项目有没有用。TypeScript 项目目前只评函数调用。</p></section>')


def _doubt(found: dict, kind: str) -> str:
    if not (count := found.get(kind)):
        return NONE
    checked = count["said seen"] + count["said doubtful"]
    share = 100 * count["said doubtful"] / checked if checked else 0
    return (f'{count["said doubtful"]:,} <span class="muted">/ {checked:,}'
            + (f'（{share:.1f}%）' if count["said doubtful"] else "") + "</span>")


def _wrong(projects: list[dict], now: dict) -> str:
    rows = []
    for project in projects:
        found = now[project["name"]]
        rows.append((_link(project), str(found["routes"]["wrong"]) if "routes" in found else NONE,
                     _doubt(found, "tables"), _doubt(found, "calls")))
    return ('<section><h2 id="wrong">说错了多少</h2>'
            '<p class="sub">reqkb 说有、但没有得到证实的数量。斜杠后面是能核对的总数。</p>'
            + _table(("项目", "不存在的接口", "可疑的表", "可疑的调用"), rows, "num")
            + '<p class="sub after"><b>可疑不等于错。</b>相关代码执行过，却没有碰到这张表或这个函数，就算可疑。'
            "命中缓存、没有数据所以没往下查、调用被装饰器隔开，都会算进来。测试没有执行到的代码，不知道对错，不算在内。</p></section>")


def _chart(project: dict, rounds: list[dict], kind: str) -> str:
    """One project over the rounds. The value under the pointer takes the
    corner where the first and the last value stand otherwise."""
    width, height, left, right, top, bottom = 260, 142, 30, 8, 34, 20
    step = (width - left - right) / max(1, len(rounds) - 1)

    def y(value: float) -> float:
        return top + (height - top - bottom) * (1 - value / 100)

    points = [(left + i * step, value, one["name"]) for i, one in enumerate(rounds)
              if (value := rate(one["scores"].get(project["name"], {}), kind)) is not None]
    grid = "".join(f'<line class="c-grid" x1="{left}" x2="{width - right}" y1="{y(v)}" y2="{y(v)}"/>'
                   f'<text class="c-tick" x="{left - 6}" y="{y(v) + 3.5}" text-anchor="end">{v}</text>'
                   for v in (0, 50, 100))
    ticks = "".join(
        f'<text class="c-tick" x="{left + i * step:.1f}" y="{height - 5}" text-anchor="'
        f'{"start" if not i else "end" if i == len(rounds) - 1 else "middle"}">{one["name"]}</text>'
        for i, one in enumerate(rounds) if i in (0, len(rounds) - 1))
    line = " ".join(f"{x:.1f},{y(value):.1f}" for x, value, _ in points)
    marks = "".join(
        f'<g class="c-point" tabindex="0" role="img" aria-label="{name} {percent(value)}">'
        f'<rect x="{x - step / 2:.1f}" y="{top - 8}" width="{step:.1f}" height="{height - top + 8}"/>'
        f'<line class="c-cross" x1="{x:.1f}" x2="{x:.1f}" y1="{top}" y2="{height - bottom}"/>'
        f'<circle cx="{x:.1f}" cy="{y(value):.1f}" r="4"/>'
        f'<text class="c-tip" x="{width}" y="14">{name} <tspan>{percent(value)}</tspan></text></g>'
        for x, value, name in points)
    first, last = points[0][1], points[-1][1]
    summary = f"<tspan>{percent(last)}</tspan>" if abs(last - first) < .05 else f"{percent(first)} → <tspan>{percent(last)}</tspan>"
    name = html.escape(project["name"])
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" role="group" aria-label="{name} 每轮确定找到的表">'
            f'<text class="c-name" x="0" y="14">{name}</text><text class="c-sum" x="{width}" y="14">{summary}</text>'
            f'{grid}{ticks}<polyline class="c-line" points="{line}"/>{marks}</svg>')


def _changes(before: dict, after: dict) -> list[str]:
    """What moved by a point or more, the most first."""
    moved = []
    for name, found in after["scores"].items():
        for kind, (label, _) in KINDS.items():
            old, new = rate(before["scores"].get(name, {}), kind), rate(found, kind)
            if old is not None and new is not None and abs(new - old) >= 1:
                moved.append((abs(new - old), f"{html.escape(name)} 的{label} {percent(old)} → <b>{percent(new)}</b>"))
    return [text for _, text in sorted(moved, reverse=True)]


def _doubtful(before: dict, after: dict) -> str:
    """How the doubtful ones changed, on the projects both rounds have."""
    parts = []
    for kind, label in (("tables", "可疑的表"), ("calls", "可疑的调用")):
        both = [name for name, found in after["scores"].items()
                if kind in found and kind in before["scores"].get(name, {})]
        old, new = (sum(one["scores"][name][kind]["said doubtful"] for name in both) for one in (before, after))
        parts.append(f"{label} {old} → {new}" if old != new else f"{label}没变（{new}）")
    return "，".join(parts)


def _rounds(projects: list[dict], rounds: list[dict]) -> str:
    charts = "".join(_chart(p, rounds, "tables") for p in projects if "tables" in rounds[-1]["scores"][p["name"]])
    notes = []
    for before, one in reversed(list(zip(rounds, rounds[1:]))):
        links = "、".join(f'<a href="{REPO_URL}/pull/{n}">#{n}</a>' for n in one["prs"])
        meta = " · ".join(x for x in (one["date"], f"{len(one['scores'])} 个项目", links and f"PR {links}") if x)
        changes = _changes(before, one)
        body = (f"<p>{html.escape(one['note'])}</p>"
                + ("<ul>" + "".join(f"<li>{c}</li>" for c in changes[:6]) + "</ul>" if changes else "")
                + (f'<p class="muted">另有 {len(changes) - 6} 项变化，见下面的表。</p>' if len(changes) > 6 else "")
                + f'<p class="muted">{_doubtful(before, one)}。</p>')
        notes.append(f'<div class="tile round"><h3>{one["name"]}</h3><p class="muted">{meta}</p>{body}</div>')
    rows = []
    for project in projects:
        for kind, (label, _) in KINDS.items():
            values = [rate(one["scores"].get(project["name"], {}), kind) for one in rounds]
            if any(v is not None for v in values):
                rows.append((html.escape(project["name"]), label,
                             *("" if v is None else percent(v) for v in values)))
    return ('<section><h2 id="rounds">每轮的变化</h2>'
            '<p class="sub">每轮从打分结果里找问题，改 reqkb，再重新打分。起点是还没改时的分数。下图是每个项目“确定找到的表”的比例，单位是 %。</p>'
            f'<div class="charts">{charts}</div>'
            f'<div class="grid g3 after">{"".join(notes)}</div>'
            '<details class="fold"><summary>用表格看每轮的分数</summary>'
            + _table(("项目", "查什么", *(one["name"] for one in rounds)), rows, "num")
            + '<p class="sub after">空格是那一轮还没有这个项目，或者 reqkb 没跑完（unleash 在第二轮才修好）。'
            "标准答案补录过几次，所以前后两轮的总数可能略有不同。</p></details></section>")


def evaluation_html() -> str:
    projects, now, rounds = load()

    def confirmed(kind: str) -> str:
        seen, doubtful = (sum(found[kind][key] for found in now.values() if kind in found)
                          for key in ("said seen", "said doubtful"))
        return percent(100 * seen / (seen + doubtful))

    real, sure = (sum(found["tables"][key] for found in now.values() if "tables" in found) for key in ("real", "sure"))
    held = sum(project["use"] == "held-out" for project in projects)
    tiles = ((confirmed("calls"), "说有的函数调用里，得到证实的"), (confirmed("tables"), "说有的数据表里，得到证实的"),
             (percent(100 * sure / real), "真正用到的表里，确定找到的"))
    sources = (("接口", "项目启动后，框架自己的路由表"),
               ("数据表", "跑项目自己的测试，记下处理每个请求时真正发出的 SQL"),
               ("函数调用（Python）", "跑测试时真正发生的调用"),
               ("函数调用（Java）", "跑测试时真正发生的调用"),
               ("函数调用（TypeScript）", "TypeScript 编译器解析出的调用"))
    return (
        '<div class="page-header"><nav class="crumb" aria-label="面包屑导航"><a href="../index.html">首页</a>'
        '<span class="crumb-sep">/</span><span>评测</span></nav><h1>用开源项目给 reqkb 打分</h1>'
        f'<p class="lead">拿 {len(projects)} 个 GitHub 上的开源项目，看 reqkb 找到了多少、说错了多少。'
        '标准答案来自这些项目自己的运行结果，不来自 reqkb。</p></div>'
        '<section class="evaluation-top"><div class="grid g3 spans">'
        + "".join(f'<div class="tile"><p class="span-n">{n}</p><p>{text}</p></div>' for n, text in tiles)
        + '</div><p class="sub after"><b>说出来的大多可信，但会漏，漏得最多的是数据表。</b>'
        "所以没列出来只能说“没有查到”，不能说“没有”。上面是所有项目加在一起算的，各项目差别很大。</p></section>"
        + _found(projects, now) + _wrong(projects, now) + _rounds(projects, rounds)
        + '<section><h2 id="how">怎么打的分</h2>'
        + _table(("查什么", "标准答案从哪来"), list(sources))
        + f'<ul class="after"><li>{len(projects) - held} 个项目可以看漏掉的例子、对着改；另外 {held} 个只打分，防止只对见过的项目有效。</li>'
        "<li>测试没有覆盖的接口，没有数据表的答案，所以数据表的分数只说明测试过的接口。</li>"
        "<li>每个项目固定用同一个提交，分数变化来自 reqkb 的改动，少数来自补录标准答案。</li>"
        "<li>每次改进都重新打分，这一页在网站更新时读取最新的分数。</li></ul>"
        f'<p class="sub after">自己跑一遍、加一个项目，见<a href="{REPO_URL}/blob/main/docs/self-eval.md">自我评测的说明</a>；'
        f'原始分数在 <a href="{REPO_URL}/tree/main/tools/selfeval">tools/selfeval</a>。</p></section>')
