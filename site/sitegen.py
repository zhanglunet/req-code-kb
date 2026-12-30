#!/usr/bin/env python3
"""Static site generator for req-code-kb knowledge bases. Stdlib only.

Input:  one or more kb/ directories (index.json + requirements/*.md),
        listed in sources.json.
Output: dist/ — index.html plus one HTML page per requirement, with
        Mermaid call-chain diagrams rendered by a vendored mermaid.js.

Usage:
    python3 sitegen.py [--config sources.json] [--out dist]
                       [--base-url https://req-code-kb.pages.dev]

Re-running after new knowledge pages are settled picks them up
automatically; no page HTML is ever hand-written.

Safety: lines that leak local absolute paths (the "来源：/home/..."
line some pages carry) are dropped before rendering, and sources.json
itself is never copied into dist/.
"""
import argparse
import html
import json
import posixpath
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from developers import developers_html
from evaluation import evaluation_html
from home import GUIDE, MOVED_SCRIPT, guide_html, home_html
from menu import footer_html, menu_html
from knowledge import build_graph
from wiki import build_wiki

ROOT = Path(__file__).resolve().parent
CJK = r"\u4e00-\u9fff"
_CJK_END = re.compile("[" + CJK + "]$")
_CJK_START = re.compile("^[" + CJK + "]")


# ---------------------------------------------------------------- Markdown
def _join_lines(lines: list[str]) -> str:
    """Join wrapped lines: no space between CJK fragments, space otherwise."""
    out = ""
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        if not out:
            out = ln
        elif _CJK_END.search(out) or _CJK_START.match(ln):
            out += ln
        else:
            out += " " + ln
    return out


def inline(text: str) -> str:
    """Inline markup: `code`, ![alt](src), [text](url), **bold**, *italic*."""
    # Code is set aside first, so that it can stand inside a link or bold text.
    codes: list[str] = []

    def keep(match: re.Match) -> str:
        codes.append("<code>" + html.escape(match[1]) + "</code>")
        return f"\0{len(codes) - 1}\0"

    s = html.escape(re.sub(r"`([^`]+)`", keep, text))
    s = re.sub(
        r"!\[([^\]]*)\]\(([^)\s]+)\)",
        r'<img src="\2" alt="\1" loading="lazy">',
        s,
    )
    s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", s)
    return re.sub(r"\0(\d+)\0", lambda m: codes[int(m[1])], s)


def _split_row(line: str) -> list[str]:
    cells = line.strip().strip("|").split("|")
    return [c.strip() for c in cells]


def _is_sep(line: str) -> bool:
    cells = _split_row(line)
    return bool(cells) and all(re.match(r"^:?-{3,}:?$", c) for c in cells)


def _anchor(text: str) -> str:
    """Slug for a heading id: keep word chars + CJK, collapse the rest."""
    plain = re.sub(r"[`*_]", "", text)
    slug = re.sub(r"[^\w\u4e00-\u9fff]+", "-", plain).strip("-").lower()
    return slug or "section"


_REL_BADGE = {
    "种子": '<span class="rel-badge rel-seed">种子</span>',
    "1 跳邻居": '<span class="rel-badge rel-hop1">1 跳邻居</span>',
    "2 跳邻居": '<span class="rel-badge rel-hop2">2 跳邻居</span>',
}


def _render_cell(cell: str) -> str:
    badge = _REL_BADGE.get(cell.strip())
    return badge if badge is not None else inline(cell)


def md_to_html(
    text: str, *, strip_first_h1: bool = False
) -> tuple[str, bool, list[tuple[int, str, str]]]:
    """Render the Markdown subset the knowledge pages use.

    Returns (html, has_mermaid, headings). Headings are (level, text,
    anchor); h2/h3 get id attributes so a per-page table of contents
    can link into them. Handles headings, paragraphs, flat lists
    (incl. task lists), GFM tables, fenced code blocks (mermaid gets
    a .mermaid-card wrapper), hr and blockquotes.
    """
    lines = text.splitlines()
    out: list[str] = []
    headings: list[tuple[int, str, str]] = []
    seen_anchors: dict[str, int] = {}
    has_mermaid = False
    skipped_h1 = False
    i = 0
    n = len(lines)

    def flush_para(buf: list[str]) -> None:
        if buf:
            out.append("<p>" + inline(_join_lines(buf)) + "</p>")
            buf.clear()

    para: list[str] = []
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            flush_para(para)
            i += 1
            continue
        if stripped.startswith("```"):
            flush_para(para)
            lang = stripped[3:].strip().lower()
            buf: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1  # closing fence
            body = html.escape("\n".join(buf))
            if lang == "mermaid":
                has_mermaid = True
                out.append(
                    '<div class="mermaid-card">'
                    '<div class="mermaid-bar">'
                    '<span>调用链图 · Mermaid 本地渲染</span>'
                    '<button type="button" class="mermaid-expand" aria-expanded="false">宽屏展开</button>'
                    '</div>'
                    '<pre class="mermaid">' + body + "</pre></div>"
                )
            elif lang:
                out.append(
                    '<pre><code class="language-' + html.escape(lang) + '">'
                    + body + "</code></pre>"
                )
            else:
                out.append("<pre><code>" + body + "</code></pre>")
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            flush_para(para)
            level = len(m.group(1))
            text = m.group(2).strip()
            if strip_first_h1 and level == 1 and not skipped_h1:
                skipped_h1 = True
                i += 1
                continue
            anchor = _anchor(text)
            seen_anchors[anchor] = seen_anchors.get(anchor, 0) + 1
            if seen_anchors[anchor] > 1:
                anchor = f"{anchor}-{seen_anchors[anchor]}"
            headings.append((level, text, anchor))
            out.append(f'<h{level} id="{anchor}">' + inline(text) + f"</h{level}>")
            i += 1
            continue
        if stripped in ("---", "***", "___"):
            flush_para(para)
            out.append("<hr>")
            i += 1
            continue
        if stripped.startswith("|") and i + 1 < n and _is_sep(lines[i + 1]):
            flush_para(para)
            header = _split_row(stripped)
            rows: list[list[str]] = []
            i += 2
            while i < n and lines[i].strip().startswith("|"):
                rows.append(_split_row(lines[i]))
                i += 1
            th = "".join("<th>" + inline(c) + "</th>" for c in header)
            trs = "".join(
                "<tr>" + "".join("<td>" + _render_cell(c) + "</td>" for c in r) + "</tr>"
                for r in rows
            )
            out.append(
                '<div class="table-wrap"><table><thead><tr>' + th
                + "</tr></thead><tbody>" + trs + "</tbody></table></div>"
            )
            continue
        if stripped.startswith("> "):
            flush_para(para)
            buf = []
            while i < n and lines[i].strip().startswith("> "):
                buf.append(lines[i].strip()[2:])
                i += 1
            out.append("<blockquote><p>" + inline(_join_lines(buf)) + "</p></blockquote>")
            continue
        m = re.match(r"^[-*]\s+(.*)$", stripped)
        om = re.match(r"^\d+\.\s+(.*)$", stripped)
        if m or om:
            flush_para(para)
            ordered = bool(om)
            items: list[str] = []
            tag = "ol" if ordered else "ul"
            while i < n:
                cur = lines[i].strip()
                mm = re.match(r"^[-*]\s+(.*)$", cur)
                oo = re.match(r"^\d+\.\s+(.*)$", cur)
                if (ordered and not oo) or (not ordered and not mm):
                    # Wrapped continuation of the current item.
                    if cur and items and not cur.startswith(("#", "```", "|", "> ")):
                        items[-1] += "\n" + cur
                        i += 1
                        continue
                    break
                items.append((oo or mm).group(1))
                i += 1
            lis = []
            for it in items:
                it = it.strip()
                task = re.match(r"^\[([ xX])\]\s*(.*)$", it, re.S)
                if task:
                    checked = " checked" if task.group(1).lower() == "x" else ""
                    lis.append(
                        '<li><input type="checkbox" disabled' + checked + "> "
                        + inline(_join_lines(task.group(2).splitlines())) + "</li>"
                    )
                else:
                    lis.append("<li>" + inline(_join_lines(it.splitlines())) + "</li>")
            out.append(f"<{tag}>" + "".join(lis) + f"</{tag}>")
            continue
        para.append(line)
        i += 1
    flush_para(para)
    return "".join(out), has_mermaid, headings


def toc_html(headings: list[tuple[int, str, str]]) -> str:
    """Per-page table of contents: sticky sidebar links to the h2 sections."""
    items = [(t, a) for lvl, t, a in headings if lvl == 2]
    if not items:
        return ""
    links = "".join(
        f'<a href="#{a}">{html.escape(t)}</a>' for t, a in items
    )
    return (
        '<aside class="doc-aside">'
        '<nav class="toc" aria-label="本页目录">'
        '<p class="toc-title">本页目录</p>'
        f'<div class="toc-list">{links}</div>'
        "</nav></aside>"
    )


# ------------------------------------------------------------- page parsing
LOCAL_PATH = re.compile(r"/home/|/tmp/|file://")


def sanitize(text: str) -> str:
    """Drop lines that leak local absolute paths (e.g. 来源：/home/...)."""
    return "\n".join(ln for ln in text.splitlines() if not LOCAL_PATH.search(ln))


def extract_title(md: str) -> str:
    for ln in md.splitlines():
        if ln.startswith("# "):
            return ln[2:].strip()
    return "知识页"


def extract_summary(md: str, limit: int = 110) -> str:
    """First paragraph of the ## 背景 section, as plain text."""
    lines = md.splitlines()
    start = None
    for idx, ln in enumerate(lines):
        if ln.strip() == "## 背景":
            start = idx + 1
            break
    if start is None:
        return ""
    buf: list[str] = []
    for ln in lines[start:]:
        if ln.startswith("## "):
            break
        if ln.strip():
            buf.append(ln.strip())
        elif buf:
            break
    text = _join_lines(buf)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("`", "").replace("**", "")
    return (text[:limit] + "…") if len(text) > limit else text


def count_table_rows(md: str) -> int:
    """Rows of the first GFM table (the file list)."""
    lines = md.splitlines()
    for idx, ln in enumerate(lines):
        if ln.strip().startswith("|") and idx + 1 < len(lines) and _is_sep(lines[idx + 1]):
            count = 0
            j = idx + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                count += 1
                j += 1
            return count
    return 0


# ------------------------------------------------------------- page visuals
# Homepage flow + blind-test chart, and per-page file/token visuals.
# All inline SVG/CSS, no JavaScript libraries, no CDN.

FLOW_HTML = (
    '<div class="flow" role="img" aria-label="建库流程：需求文档、抽种子、调用图一跳、'
    'PageRank 二跳、8000 token 预算、人工确认、知识页">'
    '<span class="step"><span class="step-idx">01</span>需求文档</span><span class="arrow">→</span>'
    '<span class="step"><span class="step-idx">02</span>抽标识符当种子</span><span class="arrow">→</span>'
    '<span class="step"><span class="step-idx">03</span>调用图 1 跳邻居</span><span class="arrow">→</span>'
    '<span class="step"><span class="step-idx">04</span>PageRank 过滤 2 跳</span><span class="arrow">→</span>'
    '<span class="step"><span class="step-idx">05</span>8000 token 截断</span><span class="arrow">→</span>'
    '<span class="step"><span class="step-idx">06</span>人工确认</span><span class="arrow">→</span>'
    '<span class="step strong"><span class="step-idx">07</span>知识页</span></div>'
)

BLIND_SVG = (
    '<svg class="bars" viewBox="0 0 420 78" role="img" '
    'aria-label="盲测召回：3896 题找回 5 个中的 3 个，3878 题找回 4 个中的 2 个">'
    '<text x="0" y="18" class="bar-label">#3896</text>'
    '<rect x="54" y="6" width="296" height="14" rx="7" class="bar-track"/>'
    '<rect x="54" y="6" width="178" height="14" rx="7" class="bar-fill"/>'
    '<text x="360" y="18" class="bar-value">3 / 5</text>'
    '<text x="0" y="54" class="bar-label">#3878</text>'
    '<rect x="54" y="42" width="296" height="14" rx="7" class="bar-track"/>'
    '<rect x="54" y="42" width="148" height="14" rx="7" class="bar-fill"/>'
    '<text x="360" y="54" class="bar-value">2 / 4</text>'
    '</svg>'
    '<p class="muted">召回率：只给需求描述、仓库回到改动前提交，对照真实改动文件；'
    'CHANGES.md 在改动前不存在，可达上限为 4/5 与 3/4，核心改动文件均在清单内。</p>'
)

SEARCH_BOX_HTML = (
    '<div class="search-box">'
    '<svg class="search-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>'
    '<input type="search" id="kb-search" class="search-input" '
    'placeholder="筛选知识页、仓库或关键词…" aria-label="筛选知识页">'
    '<span id="kb-search-count" class="search-count"></span>'
    '</div>'
)

_REL_ROW = re.compile(r"^\|\s*\[.*?\]\(.*?\)\s*\|\s*([^|]+?)\s*\|", re.M)
_TOKEN_TOTAL = re.compile(r"约\s*([\d,]+)\s*tokens")


def extract_relation_counts(md: str) -> dict[str, int]:
    """Count files by 关联 column （种子 / 1 跳邻居 / 2 跳邻居）."""
    counts: dict[str, int] = {}
    for m in _REL_ROW.finditer(md):
        rel = m.group(1).strip()
        counts[rel] = counts.get(rel, 0) + 1
    return counts


def extract_token_total(md: str) -> int | None:
    m = _TOKEN_TOTAL.search(md)
    return int(m.group(1).replace(",", "")) if m else None


def page_viz_html(md: str) -> str:
    """Per-page visual summary: file-origin stacked bar + token budget bar."""
    counts = extract_relation_counts(md)
    total = extract_token_total(md)
    if not counts and total is None:
        return ""
    parts: list[str] = ['<div class="page-viz">']
    if counts:
        n = sum(counts.values())
        colors = {"种子": "var(--seed)", "1 跳邻居": "var(--hop1)", "2 跳邻居": "var(--hop2)"}
        segs = "".join(
            f'<span style="width:{c / n * 100:.1f}%;background:{colors.get(k, "var(--muted)")}" '
            f'title="{html.escape(k)} {c} 个"></span>'
            for k, c in counts.items()
        )
        legend_items = "".join(
            '<span class="legend-item">'
            f'<span class="legend-dot" style="background:{colors.get(k, "var(--muted)")}"></span>'
            f'{html.escape(k)} {c} 个</span>'
            for k, c in counts.items()
        )
        parts.append(
            '<div class="viz-block">'
            f'<div class="viz-head"><h3>文件来源分布</h3><span class="viz-stat">共 {n} 个文件</span></div>'
            f'<div class="stackbar">{segs}</div>'
            f'<div class="viz-legend">{legend_items}</div></div>'
        )
    if total is not None:
        pct = min(total / 8000 * 100, 100)
        parts.append(
            '<div class="viz-block">'
            f'<div class="viz-head"><h3>Token 预算占用</h3><span class="viz-stat">{pct:.0f}%</span></div>'
            f'<div class="budgetbar"><span style="width:{pct:.1f}%"></span></div>'
            f'<div class="viz-legend"><span>约 {total:,} / 8,000 tokens（预算内截断）</span></div></div>'
        )
    parts.append("</div>")
    return "".join(parts)


# ------------------------------------------------------------------- build
def render_template(name: str, **kw: str) -> str:
    tpl = (ROOT / "templates" / name).read_text(encoding="utf-8")
    if name == "base.html":  # inline, so that its colours follow the theme switch
        logo = (BRAND_DIR / "logo-small.svg").read_text(encoding="utf-8").strip()
        tpl = tpl.replace("{{menu}}", menu_html()).replace("{{site_map}}", footer_html())
        tpl = tpl.replace("{{logo}}", logo.replace('role="img" aria-label="码需知"', 'class="brand-mark" width="30" height="30" aria-hidden="true"'))
    for key, val in kw.items():
        tpl = tpl.replace("{{" + key + "}}", val)
    return tpl


def _render_card(page: dict, href: str, shared_links: list[str], heading_tag: str = "h4") -> str:
    badges = [f'<span class="pill">{page["file_count"]} 个文件</span>']
    if page.get("token_total"):
        badges.append(f'<span class="pill">约 {page["token_total"]:,} tokens</span>')
    if page.get("level"):
        badges.append(f'<span class="pill pill-accent">分级 {html.escape(page["level"])}</span>')
    elif page["shared"]:
        badges.append(f'<span class="pill">{len(page["shared"])} 个关联需求</span>')
    shared_html = (
        '<div class="card-shared"><span>相关需求</span>' + "".join(shared_links) + "</div>"
        if shared_links else ""
    )
    search_blob = " ".join([
        page["id"],
        page["title"],
        page["summary"],
        page["source"]["title"],
        page["source"]["repo_name"],
        " ".join(page["shared"]),
    ]).lower()
    return (
        f'<article class="card" data-search="{html.escape(search_blob, quote=True)}">'
        f'<div class="card-top"><{heading_tag}><a href="{href}">{html.escape(page["title"])}</a></{heading_tag}></div>'
        f'<p class="card-summary">{html.escape(page["summary"])}</p>'
        f'<div class="card-badges">{"".join(badges)}</div>'
        f"{shared_html}</article>"
    )


# ------------------------------------------------------------ usage docs
REPO_URL = "https://github.com/zhanglunet/req-code-kb"
RAW_URL = "https://raw.githubusercontent.com/zhanglunet/req-code-kb/main"
DOCS_DIR = ROOT.parent / "docs"
BRAND_DIR = DOCS_DIR / "brand"
# Pages of docs/ shown on the site, in reading order: file and summary.
DOCS = (
    ("agent", "发给 AI 助手一句话就能开始：装好命令，查改一处会影响谁，怎么回答。"),
    ("ways", "一张表看全：命令行、AI 技能、插件、项目说明文件、MCP、数据文件和网页，各适合谁，怎么开始。"),
    ("use-in-your-project", "安装、改代码前先查、写图谱文件、合并后自动更新网页，一共四步。"),
    ("for-ai", "让 Claude Code 等 AI 工具读这一页，自己完成接入，并在改代码前先查。"),
    ("skills", "装进 Claude Code、Cursor、Codex 后，直接用一句话问，不用记命令。"),
    ("example-open-free-router", "一个公开项目接入后，网页和命令行里看到了什么。"),
    ("trace", "图谱文件的规则，以及怎么判断一个提交、一个函数属于哪条需求。"),
    ("chain", "从一个接口、任务或命令查到它经过的函数、SQL 和数据表，也能从表反查。"),
    ("flow", "把一个接口做的事画成流程图，让 AI 写成业务同事能看懂的说明，再核对每一句的出处。"),
    ("ontology", "业务人员说“订单”，直接查到相关的表、接口、代码和需求，不用先知道表名。"),
    ("facts", "上线后导出这个版本的接口、函数、表和需求，给别的系统比对或存档。"),
    ("mcp", "让 AI 工具和智能体查已上线版本，只读，不需要源码。"),
    ("repo-wiki-plan", "用码需知搭建类似 DeepWiki 的可核验开源百科站：架构、核验流水线、成本预算与三阶段路线。"),
)
_MD_LINK = re.compile(r"(\]\()([^)\s]+)(\))")


def doc_links(md: str) -> str:
    """Point links between docs at their pages here, and links to other
    files of the repository at GitHub."""
    shown = {name + ".md" for name, _ in DOCS}

    def target(match: re.Match) -> str:
        path, mark, anchor = match[2].partition("#")
        if not path or "://" in path or path.startswith("images/"):
            return match[0]
        if path in shown:
            path = path.removesuffix(".md") + ".html"
        else:
            path = posixpath.normpath("docs/" + path)
            view = "tree" if (ROOT.parent / path).is_dir() else "blob"
            path = f"{REPO_URL}/{view}/main/{path}"
        return match[1] + path + mark + anchor + match[3]

    return _MD_LINK.sub(target, md)


def ai_prompt() -> str:
    """The text to hand to an AI tool: the first text block of the guide."""
    guide = (DOCS_DIR / "use-in-your-project.md").read_text(encoding="utf-8")
    return re.search(r"^```text\n(.*?)\n```", guide, re.S | re.M)[1]


def build_docs(out_dir: Path, generated: str) -> list[str]:
    """docs/: one page for each of DOCS and a list of them."""
    out = out_dir / "docs"
    shutil.copytree(DOCS_DIR / "images", out / "images")
    crumb = ('<nav class="crumb" aria-label="面包屑导航"><a href="../index.html">首页</a>'
             '<span class="crumb-sep">/</span>')
    cards = []
    for name, summary in DOCS:
        md = (DOCS_DIR / f"{name}.md").read_text(encoding="utf-8")
        title = extract_title(md)
        body, has_mermaid, headings = md_to_html(doc_links(md), strip_first_h1=True)
        header = (
            f'<div class="page-header">{crumb}<a href="index.html">使用文档</a>'
            f'<span class="crumb-sep">/</span><span>{html.escape(title)}</span></nav>'
            f'<h1>{html.escape(title)}</h1><div class="page-meta-row">'
            f'<a class="pill" href="{REPO_URL}/blob/main/docs/{name}.md" target="_blank" '
            'rel="noopener noreferrer">在 GitHub 上看</a>'
            f'<a class="pill" href="{RAW_URL}/docs/{name}.md" target="_blank" '
            'rel="noopener noreferrer">Markdown 原文</a></div></div>'
        )
        (out / f"{name}.html").write_text(render_template(
            "base.html", title=title, description=html.escape(summary, quote=True),
            body_class="page-doc", root="../",
            content=header + f'<div class="doc-layout"><article class="doc-main">{body}</article>'
            + toc_html(headings) + "</div>",
            generated=generated,
            mermaid='<script src="../assets/mermaid.min.js"></script>' if has_mermaid else ""), encoding="utf-8")
        cards.append(
            f'<article class="card"><div class="card-top"><h2><a href="{name}.html">'
            f'{html.escape(title)}</a></h2></div>'
            f'<p class="card-summary">{html.escape(summary)}</p></article>')
    lead = "查一条需求改了哪些代码、改一个文件会波及哪里，并在每次合并后得到新的图谱网页。"
    (out / "index.html").write_text(render_template(
        "base.html", title="使用文档", description=lead, body_class="page-source", root="../",
        content=f'<div class="l2-hero">{crumb}<span>使用文档</span></nav><h1>使用文档</h1>'
        f'<p class="lead">{lead}</p></div><div class="cards doc-cards">{"".join(cards)}</div>',
        generated=generated, mermaid=""), encoding="utf-8")
    # The address in the text people paste to an agent (home.AGENT_ASK).
    shutil.copy(DOCS_DIR / "agent.md", out_dir / "agent.md")
    # What AI tools look for at the root of a site (llmstxt.org).
    wiki_llms = ""
    wiki_dir = ROOT / "wiki"
    if wiki_dir.is_dir():
        items = []
        for p in sorted(wiki_dir.glob("*.json")):
            ov = json.loads(p.read_text(encoding="utf-8"))
            items.append(
                f"- [{ov['project']} 代码百科](https://req-code-kb.pages.dev/wiki/{ov['project']}/llms.txt): {ov['tagline']}\n"
            )
        if items:
            wiki_llms = "\n## 代码百科样板\n\n" + "".join(items)
    (out_dir / "llms.txt").write_text(
        "# 码需知 reqkb（需求代码知识库，Requirement Code Knowledge Base）\n\n> 查一条需求改了哪些代码、改一个文件会波及哪里的命令行工具 reqkb。"
        "马上要用，先读“给 agent 的快速上手”；要给整个项目接入，读“给 AI 的接入说明”。\n\n## 文档\n\n"
        + "".join(f"- [{extract_title((DOCS_DIR / f'{name}.md').read_text(encoding='utf-8'))}]"
                  f"({RAW_URL}/docs/{name}.md): {summary}\n" for name, summary in DOCS)
        + wiki_llms,
        encoding="utf-8")
    return ["docs/", *(f"docs/{name}.html" for name, _ in DOCS)]


def build_demo(out_dir: Path, generated: str) -> tuple[dict, list[str]]:
    """demo/: questions about public projects, with the stored answers of
    tools/site_demo.py, and the pages reqkb made for them. The first project
    is at demo/ itself. Gives its answers, for the home page, and the pages."""
    shutil.copy(ROOT / "templates" / "demo.js", out_dir / "assets" / "demo.js")
    projects = json.loads((ROOT / "demo" / "projects.json").read_text(encoding="utf-8"))
    first, urls = {}, []
    for i, project in enumerate(projects):
        url, root = (f"demo/{project['id']}/", "../../") if i else ("demo/", "../")
        out, stored = out_dir / url, ROOT / "demo" / project["id"]
        out.mkdir()
        pages = [("chain.html", "调用链网页")] + [("map.html", "图谱网页")] * project.get("map", False)
        for name, _ in pages:
            shutil.copy(stored / name, out / name)
        links = list(pages)
        if (ROOT / "graph" / f"{project['id']}.json").exists():
            links.append((f"{root}graph/index.html#/{project['id']}", "全量图谱"))
        licence = f"LICENSE-{project['id']}.txt"
        shutil.copy(stored / "LICENSE.txt", out / licence)
        demo = json.loads((stored / "answers.json").read_text(encoding="utf-8"))
        first = first or demo

        def asks(command: str, what: str) -> str:
            shown = f'"{what}"' if re.search(r"[\s<>:#]", what) else what
            return html.escape(f"reqkb {command} {shown}")

        (out / "index.html").write_text(render_template(
            "base.html", title="在线演示" if not i else f"在线演示：{project['name']}",
            description=f"在浏览器里查公开项目 {project['name']}：一条需求改了哪些代码，一个接口读写哪些表，改一个函数会影响谁。",
            body_class="page-demo", root=root,
            content=render_template(
                "demo.html", root=root, project=project["name"], about=html.escape(project["about"]),
                walk=html.escape(project["walk"]), project_url=f"{project['url']}/tree/{demo['commit']}",
                projects="".join(
                    f'<a href="{root}demo/{other["id"] + "/" if n else ""}index.html"'
                    f'{" aria-current=page" if other is project else ""}><b>{other["name"]}</b>'
                    f'<span>{html.escape(other["short"])}</span></a>' for n, other in enumerate(projects)),
                steps="".join(f'<li><button type="button" data-ask="{asks(command, what)}">{html.escape(text)}</button></li>'
                              for text, command, what in project["steps"]),
                pages=" · ".join(f'<a href="{name}">{text}</a>' for name, text in links),
                placeholder=html.escape(project["placeholder"]), pattern=html.escape(project["pattern"]),
                copyright=html.escape(project["copyright"]), licence=licence, licence_name=project["license"],
                commit=demo["commit"][:7], made_with=demo["made_with"], count=f"{len(demo['items']):,}",
                # "<" cannot end the script element early when it is written as \\u003c.
                data=json.dumps(demo, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")),
            generated=generated, mermaid=f'<script src="{root}assets/demo.js" defer></script>'),
            encoding="utf-8")
        urls.append(url)
    return first, urls


def build_evaluation(out_dir: Path, generated: str) -> None:
    out = out_dir / "evaluation"
    out.mkdir()
    (out / "index.html").write_text(render_template(
        "base.html", title="评测",
        description="用开源项目给 reqkb 打分：每个项目找到了多少接口、数据表和函数调用，说错了多少，每轮改进变了多少。",
        body_class="page-evaluation", root="../", content=evaluation_html(), generated=generated, mermaid=""),
        encoding="utf-8")


def build_site(config_path: Path, out_dir: Path, base_url: str) -> dict:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    generated = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M CST")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "assets").mkdir(parents=True)
    shutil.copy(ROOT / "assets" / "mermaid.min.js", out_dir / "assets" / "mermaid.min.js")
    shutil.copy(ROOT / "assets" / "map-business.png", out_dir / "assets" / "map-business.png")
    for name in ("favicon.svg", "icon-180.png", "social.png"):
        shutil.copy(BRAND_DIR / name, out_dir / "assets" / name)
    shutil.copy(ROOT / "templates" / "style.css", out_dir / "assets" / "style.css")
    shutil.copy(ROOT / "templates" / "app.js", out_dir / "assets" / "app.js")

    doc_urls = build_docs(out_dir, generated)
    build_graph(out_dir, generated, render_template)
    wiki_urls = build_wiki(out_dir, generated, render_template, base_url)
    demo, demo_urls = build_demo(out_dir, generated)
    build_evaluation(out_dir, generated)

    mermaid_js = '<script src="{{root}}assets/mermaid.min.js"></script>'
    all_pages: list[dict] = []
    l2_urls: list[str] = []
    index_sections: list[str] = []
    for src in config["sources"]:
        kb_dir = Path(src["kb_dir"])
        if not kb_dir.is_absolute():
            # kb_dir is relative to the repo root (the parent of site/,
            # where this generator lives). Absolute paths still work
            # for local use.
            kb_dir = ROOT.parent / kb_dir
        index_path = kb_dir / "index.json"
        index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
        req_dir = kb_dir / "requirements"
        md_files = {p.stem: p for p in sorted(req_dir.glob("*.md"))} if req_dir.exists() else {}
        page_ids = list(index.keys()) + [s for s in md_files if s not in index]
        src_dir = out_dir / src["id"]
        src_dir.mkdir(parents=True, exist_ok=True)
        cards: list[str] = []
        pages_here: list[dict] = []
        total_files = 0
        for req_id in page_ids:
            md_path = md_files.get(req_id)
            if md_path is None:
                print(f"  跳过 {req_id}：index.json 有登记但找不到 md", file=sys.stderr)
                continue
            raw = sanitize(md_path.read_text(encoding="utf-8"))
            title = extract_title(raw)
            body, has_mermaid, headings = md_to_html(raw, strip_first_h1=True)
            toc = toc_html(headings)
            viz = page_viz_html(raw)
            files = index.get(req_id, {}).get("files", [])
            file_count = len(files) or count_table_rows(raw)
            total_files += file_count
            level_m = re.search(r"分级：(\w+)", raw)
            shared = index.get(req_id, {}).get("shared_with", [])
            home_shared_chips = [
                f'<a class="chip" href="{src["id"]}/{o}.html">{html.escape(o)}</a>'
                if o in page_ids else f'<span class="chip">{html.escape(o)}</span>'
                for o in shared
            ]
            local_shared_chips = [
                f'<a class="chip" href="{o}.html">{html.escape(o)}</a>'
                if o in page_ids else f'<span class="chip">{html.escape(o)}</span>'
                for o in shared
            ]
            url = f"{src['id']}/{req_id}.html"
            summary = extract_summary(raw)
            token_total = extract_token_total(raw)
            level = level_m.group(1) if level_m else ""
            page = {
                "id": req_id, "title": title, "source": src,
                "file_count": file_count, "shared": shared,
                "summary": summary, "url": url,
                "token_total": token_total, "level": level,
            }
            all_pages.append(page)
            pages_here.append(page)
            cards.append(_render_card(page, f"{src['id']}/{req_id}.html", home_shared_chips, heading_tag="h4"))

            meta_pills = [
                f'<a class="pill" href="{html.escape(src["repo_url"], quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(src["repo_name"])}</a>',
                f'<span class="pill">{file_count} 个相关文件</span>',
            ]
            if token_total:
                meta_pills.append(f'<span class="pill">约 {token_total:,} tokens</span>')
            if level:
                meta_pills.append(f'<span class="pill pill-accent">分级 {html.escape(level)}</span>')
            if local_shared_chips:
                meta_pills.append(
                    '<span class="muted">相关需求：</span>' + "".join(local_shared_chips)
                )
            crumb = (
                f'<nav class="crumb" aria-label="面包屑导航">'
                f'<a href="../index.html">首页</a><span class="crumb-sep">/</span>'
                f'<a href="index.html">{html.escape(src["title"])}</a><span class="crumb-sep">/</span>'
                f'<span>{html.escape(title)}</span></nav>'
            )
            page_header = (
                f'<div class="page-header">{crumb}'
                f'<h1>{html.escape(title)}</h1>'
                f'<div class="page-meta-row">{"".join(meta_pills)}</div></div>'
            )
            layout_cls = "doc-layout" if toc else "doc-layout no-toc"
            doc_body = (
                f'<div class="{layout_cls}">'
                f'<article class="doc-main">{body}</article>'
                f'{toc}</div>'
            )
            page_html = render_template(
                "base.html",
                title=f"{title} · {src['title']}",
                description=summary or f"{title} 需求代码知识页",
                body_class="page-doc",
                root="../",
                content=page_header + viz + doc_body,
                generated=generated,
                mermaid=mermaid_js.replace("{{root}}", "../") if has_mermaid else "",
            )
            (src_dir / f"{req_id}.html").write_text(page_html, encoding="utf-8")

        # L2 index for this source (the middle layer of the two-level
        # index): one card per page, with token total and level, so a
        # reader can pick a page without loading the homepage's full list.
        l2_cards: list[str] = []
        for p in pages_here:
            l2_shared = [
                f'<a class="chip" href="{o}.html">{html.escape(o)}</a>'
                for o in p["shared"] if o in page_ids
            ]
            l2_cards.append(_render_card(p, f"{p['id']}.html", l2_shared, heading_tag="h3"))

        l2_html = render_template(
            "base.html",
            title=f"{src['title']} · 全部知识页",
            description=src.get("blurb", f"{src['title']} 需求知识库目录"),
            body_class="page-source",
            root="../",
            content=(
                '<div class="l2-hero">'
                f'<nav class="crumb" aria-label="面包屑导航"><a href="../index.html">首页</a>'
                f'<span class="crumb-sep">/</span><span>{html.escape(src["title"])}</span></nav>'
                f'<h1>{html.escape(src["title"])}</h1>'
                f'<p class="lead">{html.escape(src.get("blurb", ""))}</p>'
                f'<div class="page-meta-row">'
                f'<a class="pill pill-accent" href="{html.escape(src["repo_url"], quote=True)}" target="_blank" rel="noopener noreferrer">源仓库 {html.escape(src["repo_name"])} ↗</a>'
                f'<span class="pill">{len(pages_here)} 份知识页</span>'
                f'<span class="pill">共 {total_files} 个文件</span>'
                '</div></div>'
                '<div class="catalog-head">'
                '<div><h2>全部知识页</h2></div>'
                + SEARCH_BOX_HTML +
                '</div>'
                f'<section class="source-section"><div class="cards">{"".join(l2_cards)}</div></section>'
                '<div id="kb-search-empty" class="empty-state" hidden>没有匹配的知识页，换个关键词试试。</div>'
            ),
            generated=generated,
            mermaid="",
        )
        (src_dir / "index.html").write_text(l2_html, encoding="utf-8")
        l2_urls.append(f"{src['id']}/")
        index_sections.append(
            f'<section class="source-section" id="{src["id"]}">'
            f'<div class="source-header"><h3>{html.escape(src["title"])}</h3>'
            f'<a class="source-all-link" href="{src["id"]}/index.html">查看全部 {len(cards)} 页 →</a></div>'
            f'<p class="source-blurb">{html.escape(src.get("blurb", ""))}</p>'
            f'<div class="source-meta">'
            f'<span>源仓库：<a href="{html.escape(src["repo_url"], quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(src["repo_name"])}</a></span>'
            f'<span>·</span><span>{len(cards)} 页</span>'
            f'<span>·</span><span>共 {total_files} 个文件</span></div>'
            f'<div class="cards">{"".join(cards)}</div></section>'
        )

    catalog = (
        '<section>'
        '<div class="catalog-head">'
        '<div><h2 id="catalog">单条需求的知识页</h2>'
        f'<p class="sub">输入一份需求文档，按篇幅挑出相关代码，附调用关系图。这里有 {len(all_pages)} 页示例，'
        f'来自 {len(config["sources"])} 个来源。</p></div>'
        + SEARCH_BOX_HTML +
        '</div>'
        + "".join(index_sections) +
        '<div id="kb-search-empty" class="empty-state" hidden>没有匹配的知识页，换个关键词试试。</div>'
        '</section>'
    )

    methodology = (
        '<section class="method-section" id="how-it-works">'
        '<h3>知识页怎么生成，挑得准不准</h3>'
        '<div class="method-grid">'
        '<div class="panel">'
        '<h4>从需求文档到知识页</h4>'
        '<p>按需求大小选分级（<code>--level full</code> 完整、<code>lite</code> 轻量、<code>vibe</code> 随手），沉淀后重跑生成器自动入站。</p>'
        + FLOW_HTML +
        '<div class="cmd-list">'
        '<div class="cmd-item"><code>reqkb build</code><span>抽取最小上下文并沉淀知识页</span></div>'
        '<div class="cmd-item"><code>reqkb ask</code><span>检索知识库并拼接提示词</span></div>'
        '<div class="cmd-item"><code>reqkb eval</code><span>运行盲测检验文件召回率</span></div>'
        '<div class="cmd-item"><code>reqkb harvest</code><span>把真实改动回流记入知识页</span></div>'
        '</div></div>'
        '<div class="panel">'
        '<h4>pallets/click 盲测</h4>'
        '<p>拿两个已合并 PR 当考题，仅输入需求描述、仓库回到改动前提交，对照真实改动文件。详见'
        '<a href="https://github.com/zhanglunet/req-code-kb/blob/main/docs/mvp-plan.md" target="_blank" rel="noopener noreferrer">盲测方法说明</a>。</p>'
        + BLIND_SVG +
        '</div></div></section>'
    )

    shutil.copy(ROOT / "templates" / "object-map.js", out_dir / "assets" / "object-map.js")
    (out_dir / "developers").mkdir()
    for url, root, title, description, content in (
        ("index.html", "", "首页",
         "改系统之前，先看清会牵连到哪些功能和数据。写给产品、测试和项目经理：什么时候用、要准备什么、怎么一步步用。",
         MOVED_SCRIPT + home_html()),
        ("developers/index.html", "../", "开发人员",
         "reqkb 从 Git 提交和源码里算出需求、代码、接口和数据表的关系：改代码之前，先看它为哪些需求改过、会波及哪里。",
         developers_html(prompt=ai_prompt(), catalog=catalog + methodology, demo=demo)),
    ):
        (out_dir / url).write_text(render_template(
            "base.html", title=title, description=description, body_class="page-home", root=root,
            content=content.replace("{{root}}", root), generated=generated,
            mermaid="" if root else '<script src="assets/object-map.js" defer></script>'), encoding="utf-8")
    for page, name, _, lead, *_ in GUIDE:
        (out_dir / page).mkdir()
        (out_dir / page / "index.html").write_text(render_template(
            "base.html", title=name, description=html.escape(lead, quote=True), body_class="page-home page-guide",
            root="../", content=guide_html(page, ai_prompt()), generated=generated, mermaid=""), encoding="utf-8")
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{base_url}/</loc></url>\n"
        + "".join(
            f"  <url><loc>{base_url}/{u}</loc></url>\n" for u in [*(f"{page[0]}/" for page in GUIDE), "developers/", *doc_urls, *demo_urls, "evaluation/", "graph/", *wiki_urls, *l2_urls]
        )
        + "".join(
            f"  <url><loc>{base_url}/{p['url']}</loc></url>\n" for p in all_pages
        )
        + "</urlset>\n"
    )
    (out_dir / "sitemap.xml").write_text(sitemap, encoding="utf-8")
    (out_dir / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    return {
        "pages": len(all_pages),
        "sources": len(config["sources"]),
        "out": str(out_dir),
        "generated": generated,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the req-code-kb static site.")
    ap.add_argument("--config", default=str(ROOT / "sources.json"))
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--base-url", default="https://req-code-kb.pages.dev")
    args = ap.parse_args()
    stats = build_site(Path(args.config), Path(args.out), args.base_url)
    print(f"生成完毕：{stats['sources']} 个来源，{stats['pages']} 页 -> {stats['out']}（{stats['generated']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
