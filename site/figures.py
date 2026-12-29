"""The developer page's three figures: what a change touches, how to set up and
use reqkb, and how it works inside. Plain HTML, laid out in style.css, so
they reflow on a phone and follow the theme."""

import html

EXAMPLE = "docs/example-open-free-router.html"


def _box(title: str, text: str = "", *, tag: str = "", code: bool = False, kind: str = "") -> str:
    title = html.escape(title)
    return (f'<li class="fig-box {kind}">'
            + (f'<span class="fig-tag">{html.escape(tag)}</span>' if tag else "")
            + (f"<code>{title}</code>" if code else f"<strong>{title}</strong>")
            + (f"<span>{html.escape(text)}</span>" if text else "") + "</li>")


def _column(head: str, boxes: list[str]) -> str:
    return (f'<div class="fig-col"><p class="fig-head">{html.escape(head)}</p>'
            f'<ul>{"".join(boxes)}</ul></div>')


def _lines(left: int, right: int) -> str:
    """Lines from boxes stacked on the left to those on the right: one to
    each when there are as many, else all through a single box."""
    def middles(count: int) -> list[float]:
        return [(i + 0.5) * 100 / count for i in range(count)]

    if left == right:
        pairs = [(y, y) for y in middles(left)]
    else:
        pairs = [(a, b) for a in middles(left) for b in middles(right)]
    paths = "".join(f'<path d="M0 {a:.2f}C50 {a:.2f} 50 {b:.2f} 100 {b:.2f}"/>' for a, b in pairs)
    return ('<div class="fig-lines" aria-hidden="true">'
            f'<svg viewBox="0 0 100 100" preserveAspectRatio="none">{paths}</svg></div>')


def _figure(number: str, title: str, lead: str, body: str, note: str) -> str:
    return (f'<figure class="fig"><figcaption><span class="pillar-num">{number}</span>'
            f"<h3>{html.escape(title)}</h3><p>{html.escape(lead)}</p></figcaption>"
            f'{body}<p class="fig-note">{note}</p></figure>')


def _problem() -> str:
    goals = [_box("标明检查结论是实测、推断还是存疑", "PRD-174"),
             _box("让用户用自己已经付费的后端", "PRD-173"),
             _box("记下每次为什么换后端、换了之后怎样", "PRD-149")]
    users = [_box(name, code=True) for name in ("analytics.py", "cli.py", "executor.py")]
    users.append(_box("8 个测试文件", "改完至少跑这些", kind="is-test"))
    body = ('<div class="fig-row fig-problem">'
            + _column("为哪些需求改过", goals) + _lines(3, 1)
            + _column("你要改的文件", [_box("failover_audit.py", "已经接进程序", code=True,
                                            kind="is-main")])
            + _lines(1, 4) + _column("现在被谁用到", users) + "</div>")
    return _figure(
        "01 · 解决什么问题", "改一个文件之前，先看它牵连到谁",
        "左边的目的不能破坏，右边的代码可能受影响。以前靠翻提交和全文搜索，现在一条命令列出来。",
        body, f'真实例子，来自公开项目 open-free-router。<a href="{EXAMPLE}">看完整例子</a>')


def _steps(steps: list[tuple[str, str, str]]) -> str:
    return '<ol class="fig-steps">' + "".join(
        f'<li class="fig-box"><strong>{html.escape(title)}</strong><span>{html.escape(text)}</span>'
        f'<span class="fig-tag">{html.escape(who)}</span></li>' for title, text, who in steps) + "</ol>"


def _usage() -> str:
    body = (
        '<p class="fig-head">接入：做一次</p>'
        + _steps([("安装命令", "用 pipx 装 reqkb", "AI 可代做"),
                  ("起草 reqkb.json", "写明每条需求要解决什么", "AI 起草，你来核对"),
                  ("加 GitHub 工作流", "合并后自动生成网页", "AI 可代做"),
                  ("写进项目说明", "让 AI 改代码前先查", "AI 可代做")])
        + '<p class="fig-head">以后：每次改代码</p>'
        + '<div class="fig-cycle">'
        + _steps([("先查", "reqkb impact 文件路径", "你或 AI"),
                  ("改代码", "改完跑列出的测试", "你或 AI"),
                  ("提交", "标题写上需求编号", "你或 AI"),
                  ("合并", "之后图谱网页自动更新", "你来决定")])
        + '<p class="fig-return">下次再查，就包含这次的改动</p></div>')
    return _figure("02 · 怎么用", "接入一次，以后每次改代码转一圈",
                   "接入可以整件交给 Claude Code 等 AI 编程工具，合并前由你过目。", body,
                   '<a href="docs/use-in-your-project.html">看四步教程</a>')


def _inside() -> str:
    body = ('<div class="fig-row fig-inside">'
            + _column("读什么", [_box("Git 提交", "标题和分支名里的需求编号"),
                              _box("源代码", "导入、调用、继承"),
                              _box("reqkb.json", "需求的目的，人或 AI 写", code=True)])
            + _lines(3, 3)
            + _column("怎么算", [_box("提交对到需求", "得出每条需求改了哪些代码", kind="is-step"),
                              _box("找出谁在用谁", "得出改动会波及哪里", kind="is-step"),
                              _box("核对依据", "文档里找不到原句的关系不画", kind="is-step")])
            + _lines(3, 1)
            + _column("合成", [_box("图谱", "业务能力、需求、代码文件、从哪里运行", kind="is-main")])
            + _lines(1, 2)
            + _column("你看到什么", [_box("reqkb impact", "命令行回答，可输出 JSON", code=True),
                                _box("reqkb trace", "一个网页文件，GitHub 上每次合并后更新", code=True)])
            + "</div>")
    return _figure("03 · 里面怎么工作", "从提交记录和代码里算出图谱",
                   "需求改了哪些代码，看的是真实提交，不是预测。整个过程不调用大模型。", body,
                   '“谁在用谁”支持 Python、Java、TypeScript 和 JavaScript，按名字动态调用的看不出来。'
                   '<a href="docs/trace.html">看判断规则</a>')


def figures_html() -> str:
    return ('<section class="figs" id="overview"><h2>三张图看懂需求和代码图谱</h2>'
            + _problem() + _usage() + _inside() + "</section>")
