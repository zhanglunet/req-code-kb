"""Render one requirement's knowledge page (fixed-structure Markdown).

Structure: requirement excerpt, related files/functions with
``file:line`` links, a Mermaid call-chain diagram, group-message
evidence (or an honest "none yet"), and the acceptance checklist.
"""

from __future__ import annotations

import json
import os
import re

from .coverage import Coverage, percent
from .graph import Node
from .retrieve import LEVELS, Context


def github_link(repo_url: str, ref: str, path: str, line: int | None = None) -> str:
    url = f"{repo_url.rstrip('/')}/blob/{ref}/{path}"
    if line:
        url += f"#L{line}"
    return url


def render_page(ctx: Context, repo_url: str, ref: str,
                req_source: str, messages: list[dict]) -> str:
    req_text = ctx.req_text.strip()
    # The page already carries the requirement id as its title; drop a
    # duplicate top-level heading from the requirement document itself.
    first_line, _, rest = req_text.partition("\n")
    if first_line.startswith("# ") and ctx.req_id in first_line:
        req_text = rest.lstrip()
    lines = [
        f"# {ctx.req_id}",
        "",
        "## 需求原文",
        "",
        req_text,
        "",
        f"来源：{req_source}",
        "",
        "## 相关文件 / 函数",
        "",
        "| 文件 | 关联 | 命中符号 |",
        "| --- | --- | --- |",
    ]
    for entry in ctx.files:
        path = entry["path"]
        link = github_link(repo_url, ref, path)
        hop = "标题相近" if path in ctx.by_title else "历史提交相近" if path in ctx.by_history else {
            0: "种子", 1: "1 跳邻居", 2: "2 跳邻居"}.get(entry["hop"], "?")
        syms = ", ".join(
            f"`{s['name']}` (L{s['line']})" for s in entry["symbols"][:6]
        ) or "—"
        sec = entry.get("section")
        if sec is not None:
            # The winning h2 section made this file score: link to the
            # section start and show its title path + line range
            # (issue #12).
            link = github_link(repo_url, ref, path, line=sec["start_line"])
            syms = (f"§ {sec['title_path']} "
                    f"(L{sec['start_line']}-L{sec['end_line']})")
        lines.append(f"| [{path}]({link}) | {hop} | {syms} |")
    lines += [
        "",
        f"共 {len(ctx.files)} 个文件，约 {ctx.total_tokens} tokens（预算内）"
        f"，分级：{ctx.level}——{LEVELS[ctx.level]['label']}。",
        "",
        *_history_section(ctx, repo_url),
        *_coverage_section(ctx.coverage),
        "## 调用链",
        "",
        "```mermaid",
        "flowchart LR",
    ]
    edges = _mermaid_edges(ctx)
    if edges:
        lines += [f"    {a} --> {b}" for a, b in edges]
    else:
        lines.append("    %% 种子符号之间没有直接调用关系")
    lines += [
        "```",
        "",
        "## 影响面",
        "",
        "改种子文件之前先看这一节：列出调用种子符号的上游文件，"
        "也就是改动最先波及的地方（取每文件前 3 个调用者，按调用者重要性排序）。",
        "",
    ]
    if ctx.impact:
        for entry in ctx.files:
            if entry["hop"] != 0 or entry["path"] not in ctx.impact:
                continue
            callers = "、".join(
                f"`{c.rsplit(':', 1)[0]}` 的 `{c.rsplit(':', 1)[1]}`"
                for c in ctx.impact[entry["path"]]
            )
            lines.append(f"- 改 `{entry['path']}` 会波及：{callers}")
    else:
        lines.append("种子符号暂无站外调用者。")
    lines += [
        "",
        "## 群消息佐证",
        "",
    ]
    if messages:
        for msg in messages:
            lines.append(
                f"- {msg.get('time', '')} {msg.get('sender', '')}"
                f"（{msg.get('group', '')}）：{msg.get('text', '')}"
            )
    else:
        lines.append("暂无。")
    lines += [
        "",
        "## 验收",
        "",
        "- [ ] 核心改动文件在上方清单中",
        "- [ ] 召回覆盖真实改动文件（盲测见 `tests/test_blind.py`）",
        "",
    ]
    return "\n".join(lines) + "\n"


def _history_section(ctx: Context, repo_url: str) -> list[str]:
    """The old commits that speak for a file, so that a reader can check."""
    said = [(path, ctx.history[path]) for path in ctx.file_paths() if path in ctx.history]
    if not said:
        return []
    lines = ["## 历史提交", "", "以前说法相近的提交也改过这些文件，只按用词匹配，供核对：", ""]
    for path, changes in said:
        lines += [f"- `{path}`"] + [
            f"  - [{change.sha[:7]}]({repo_url.rstrip('/')}/commit/{change.sha}) {_plain(change.title)}"
            for change in changes]
    return [*lines, ""]


def _plain(text: str) -> str:
    """Text of others in one line of Markdown, with nothing in it active."""
    return re.sub(r"([\\`*_\[\]<>|~])", r"\\\1", " ".join(text.split())[:300])


def _coverage_section(coverage: Coverage | None) -> list[str]:
    if coverage is None:
        return []
    lines = ["## 未覆盖", ""]
    if coverage.share is None:
        lines.append("需求里没有可以对照的代码标识符或英文词，算不出覆盖率。")
    elif not coverage.total:
        lines.append("需求词覆盖率 100%：需求点名的标识符和英文词，在上面的文件里都能找到。")
    else:
        lines += [
            f"需求词覆盖率 {percent(coverage.share)}（越少见的词权重越高）。"
            "下面这些在上面的文件里找不到，动手前先确认是否要补看：",
            "",
        ]
        for gap in coverage.gaps:
            term = f"`{gap.term}`" if gap.named else gap.term
            if gap.files:
                where = f"另有 {gap.files} 个文件提到，先看 `{gap.example}`"
            else:
                where = "读入的文件里都没有" + (
                    "，可能是要新加的，或者代码里叫别的名字" if gap.named else "")
            lines.append(f"- {term}：{where}")
        if coverage.total > len(coverage.gaps):
            lines.append(f"- 另有 {coverage.total - len(coverage.gaps)} 个权重更低的没有列出")
    if coverage.chinese:
        lines += ["", "中文描述不参与计算，要人工对照。"]
    return [*lines, ""]


def _mermaid_edges(ctx: Context) -> list[tuple[str, str]]:
    """Seed symbol -> its 1-hop callees, as Mermaid-safe node ids."""
    edges: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in ctx.files:
        if entry["hop"] != 0:
            continue
        for sym in entry["symbols"]:
            src = _node_id(entry["path"], sym["name"])
            for _name in sym.get("callees", []):
                dst = _node_id(entry["path"], _name)
                if (src, dst) not in seen:
                    seen.add((src, dst))
                    edges.append((src, dst))
    return edges[:20]


def _node_id(path: str, qualname: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in path + "__" + qualname)


def manifest_shared_map(index: dict, req_id: str) -> dict[str, list[str]]:
    """File -> other requirement ids whose context also holds it.

    Derived from kb/index.json after update_index, so a manifest
    reflects the sharing known at build time; rebuilding a page
    refreshes its list.
    """
    own = set(index.get(req_id, {}).get("files", []))
    shared: dict[str, list[str]] = {}
    for other_id, other in index.items():
        if other_id == req_id:
            continue
        for path in other.get("files", []):
            if path in own:
                shared.setdefault(path, []).append(other_id)
    return {path: sorted(ids) for path, ids in shared.items()}


def render_manifest(ctx: Context, source_sha: str,
                    shared_map: dict[str, list[str]],
                    generated_at: str) -> str:
    """Machine-readable context manifest (issue #27), JSONL.

    One JSON object per line: a meta record, then one record per
    file in the same order as the knowledge page's table (walk
    score descending). `reason` states how the file actually
    entered the context: "doc" when a Markdown h2 section is what
    made it score (issue #12), "title" when only the requirement's
    title led to it, "history" when only earlier commits did,
    otherwise its hop distance from a seed. Neighbours also carry
    `via`, the symbol whose edge first reached them. `history` holds
    the commits that speak for a file, however it got in.
    Field order is fixed; the only field that varies
    between identical builds is `generated_at`. `coverage` is the
    share the page rounds down to a percentage (null when there is
    nothing to compare); `uncovered` holds the listed features, and
    `uncovered_total` counts those beyond the list too.
    """
    meta = {
        "type": "meta",
        "req_id": ctx.req_id,
        "generated_at": generated_at,
        "source_sha": source_sha,
        "budget_tokens": ctx.budget,
        "total_tokens": ctx.total_tokens,
        "file_count": len(ctx.files),
        "tool": "reqkb",
    }
    if ctx.coverage is not None:
        meta["coverage"] = ctx.coverage.share
        meta["uncovered"] = [
            {"term": gap.term, "weight": gap.weight, "files": gap.files, "example": gap.example}
            for gap in ctx.coverage.gaps
        ]
        meta["uncovered_total"] = ctx.coverage.total
    lines = [json.dumps(meta, ensure_ascii=False, separators=(",", ":"))]
    for entry in ctx.files:
        path = entry["path"]
        sec = entry.get("section")
        if sec is not None:
            reason = "doc"
        elif path in ctx.by_title:
            reason = "title"
        elif path in ctx.by_history:
            reason = "history"
        else:
            reason = {0: "seed", 1: "neighbor-1hop",
                      2: "neighbor-2hop"}.get(entry["hop"], "seed")
        record = {
            "type": "file",
            "path": path,
            "tokens": entry["tokens"],
            "reason": reason,
            "hop": entry["hop"],
            "score": entry["score"],
        }
        via = ctx.via.get(path)
        if via is not None:
            record["via"] = via
        if sec is not None:
            record["anchor"] = sec["title_path"]
            record["lines"] = f"L{sec['start_line']}-L{sec['end_line']}"
        if path in ctx.history:
            record["history"] = [change.sha[:7] for change in ctx.history[path]]
        record["shared_with"] = shared_map.get(path, [])
        lines.append(json.dumps(record, ensure_ascii=False,
                                separators=(",", ":")))
    return "\n".join(lines) + "\n"


def refresh_manifest_shared(kb_dir: str, index: dict,
                            current_req_id: str) -> None:
    """Keep sibling manifests' shared_with in sync with the index.

    A manifest written before a sibling requirement existed cannot
    know about the sharing yet -- the same reason update_index
    back-fills both sides of index.json. After a build, rewrite
    each sibling manifest's shared_with from the fresh index,
    preserving its meta record (generated_at/source_sha) verbatim.
    Unreadable or malformed siblings are left alone.
    """
    req_dir = os.path.join(kb_dir, "requirements")
    for other_id in index:
        if other_id == current_req_id:
            continue
        path = os.path.join(req_dir, f"{other_id}.jsonl")
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                records = [json.loads(line) for line in fh if line.strip()]
        except (OSError, ValueError):
            continue
        shared_map = manifest_shared_map(index, other_id)
        changed = False
        for record in records:
            if record.get("type") != "file":
                continue
            shared = shared_map.get(record.get("path"), [])
            if record.get("shared_with") != shared:
                record["shared_with"] = shared
                changed = True
        if changed:
            with open(path, "w", encoding="utf-8") as fh:
                for record in records:
                    fh.write(json.dumps(record, ensure_ascii=False,
                                        separators=(",", ":")) + "\n")


def update_index(kb_dir: str, ctx: Context) -> dict:
    """Maintain kb/index.json: requirement -> files, shared across reqs."""
    path = os.path.join(kb_dir, "index.json")
    index: dict = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            index = json.load(fh)
    entry = index.setdefault(ctx.req_id, {"files": [], "shared_with": []})
    entry["files"] = ctx.file_paths()
    for other_id, other in index.items():
        if other_id == ctx.req_id:
            continue
        overlaps = bool(set(other["files"]) & set(entry["files"]))
        # Sync both sides both ways: a rebuild can end the sharing too.
        for ids, peer in ((entry.setdefault("shared_with", []), other_id),
                          (other.setdefault("shared_with", []), ctx.req_id)):
            if overlaps and peer not in ids:
                ids.append(peer)
            elif not overlaps and peer in ids:
                ids.remove(peer)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, indent=2)
    return index
