#!/usr/bin/env python3
"""Generate verified /wiki/ narrative overlays from site/graph/*.json.

Stdlib only (Python 3.10+). Supports two modes:
- ``draft`` (default): deterministic, zero-LLM overlay extracted directly from
  the static graph and site/graph/about.json.
- ``llm``: sends a compact structured evidence pack to an OpenAI-compatible
  chat/completions endpoint and enforces wiki.verify_overlay() plus the
  handler invariant before saving (retries once with exact error feedback).

Usage:
    python3 tools/wiki_gen.py --all --skip-existing
    python3 tools/wiki_gen.py --project linkding --mode llm --fallback-draft
    python3 tools/wiki_gen.py --project umami --emit-prompt
    python3 tools/wiki_gen.py --verify-all
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = ROOT / "site"
if str(SITE_DIR) not in sys.path:
    sys.path.insert(0, str(SITE_DIR))

import knowledge  # noqa: E402
import wiki  # noqa: E402

NOISE_DIRS = {
    "tests", "test", "__tests__", "spec", "docs", "doc", "static", "public",
    "migrations", "alembic", "locales", "locale", "translations", "i18n",
    "openspec", ".github", ".vscode", ".devcontainer", "scripts", "script",
    "fixtures", "e2e", "stuff", "dev", "docker", "assets", "examples", "example",
    "benchmarks", "tools", "cypress", "playwright",
    "img", "images", "screenshots", "media", "contributing", "test-migrations",
}

ENTRY_GROUP_EXCLUDE = ("/<dynamic>",)


def _repo_slug(url: str) -> str:
    parsed = urlparse(url.rstrip("/"))
    path = parsed.path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = [p for p in path.split("/") if p]
    return "/".join(parts[-2:]) if len(parts) >= 2 else (path or url)


def _is_noise_dir(d: str) -> bool:
    segs = [s.lower() for s in d.strip("/").split("/") if s]
    return any(s in NOISE_DIRS or s.startswith(".") for s in segs)


def _is_overlapping(a: str, b: str) -> bool:
    pa = a.strip("/")
    pb = b.strip("/")
    return pa == pb or pa.startswith(pb + "/") or pb.startswith(pa + "/")


def _guess_layer_role(dir_path: str, file_count: int, entries: int, tables: int) -> str:
    low = dir_path.lower()
    if any(k in low for k in ("front", "client", "web", "ui", "mobile", "template")):
        return f"前端与交互界面层（{file_count} 个文件，{entries} 个入口），承载页面渲染与客户端状态。"
    if any(k in low for k in ("route", "api", "view", "controller", "app/")):
        return f"入口与接口层（{file_count} 个文件，{entries} 个入口），接收外部请求并调度下游业务。"
    if any(k in low for k in ("db", "model", "repo", "prisma", "schema", "storage", "entity")):
        return f"数据模型与持久化层（{file_count} 个文件，定义 {tables} 张表），封装表结构与读写访问。"
    if any(k in low for k in ("service", "core", "lib", "util", "module", "common", "worker", "task")):
        return f"核心业务与公共能力层（{file_count} 个文件，{entries} 个入口），承载领域逻辑与基础设施。"
    return f"主要代码模块目录（{file_count} 个文件，{entries} 个入口，定义 {tables} 张表）。"


def _guess_layer_name(dir_path: str) -> str:
    low = dir_path.lower()
    if any(k in low for k in ("front", "client", "web", "ui")):
        label = "前端界面层"
    elif "mobile" in low:
        label = "移动端应用"
    elif any(k in low for k in ("route", "api", "controller")):
        label = "接口与路由层"
    elif any(k in low for k in ("db", "model", "repo", "storage", "prisma")):
        label = "数据与模型层"
    elif any(k in low for k in ("service", "core", "common", "lib")):
        label = "核心业务与基础层"
    elif "view" in low:
        label = "视图与交互层"
    else:
        label = f"模块 {dir_path.split('/')[-1]}"
    return f"{label}（{dir_path}）"


def extract_layers(idx: wiki.GraphIndex, max_layers: int = 4) -> list[dict]:
    """Select up to 4 non-overlapping architectural layers backed by real dirs/files."""
    dir_files: Counter = Counter()
    dir_entries: Counter = Counter()
    dir_tables: Counter = Counter()
    dir_codes: Counter = Counter()

    file_entries: Counter = Counter()
    file_tables: Counter = Counter()
    file_codes: Counter = Counter()

    for erow in idx.data.get("entry", []):
        fp = idx.file_path(erow[4])
        if fp:
            file_entries[fp] += 1
    for trow in idx.data.get("table", []):
        if trow[0] == "<dynamic>":
            continue
        fp = idx.file_path(trow[2])
        if fp:
            file_tables[fp] += 1
    for crow in idx.data.get("code", []):
        fp = idx.file_path(crow[1])
        if fp:
            file_codes[fp] += 1

    # Gather 2-level directories; fall back to 1-level if too few non-noise 2-level dirs.
    candidates: set[str] = set()
    for fp in idx.file_paths:
        if "/" not in fp:
            continue
        parts = fp.split("/")
        d2 = "/".join(parts[:2]) if len(parts) >= 3 else parts[0]
        if not _is_noise_dir(d2):
            candidates.add(d2)

    # Also allow 1-level fallback if fewer than 2 non-noise 2-level dirs exist.
    if len(candidates) < 2:
        for fp in idx.file_paths:
            if "/" in fp:
                d1 = fp.split("/")[0]
                if not _is_noise_dir(d1):
                    candidates.add(d1)

    for fp in idx.file_paths:
        for cand in candidates:
            if fp.startswith(cand + "/"):
                dir_files[cand] += 1
                dir_entries[cand] += file_entries[fp]
                dir_tables[cand] += file_tables[fp]
                dir_codes[cand] += file_codes[fp]

    ranked = sorted(
        (d for d in candidates if dir_files[d] > 0),
        key=lambda d: (
            -(dir_entries[d] * 6 + dir_tables[d] * 5 + dir_codes[d] + dir_files[d] * 0.2),
            d,
        ),
    )

    chosen: list[str] = []
    for d in ranked:
        if any(_is_overlapping(d, prev) for prev in chosen):
            continue
        chosen.append(d)
        if len(chosen) >= max_layers:
            break

    # Absolute fallback if repo is mostly flat or unusual
    if not chosen:
        top = Counter(fp.split("/")[0] for fp in idx.file_paths if "/" in fp)
        chosen = [d for d, _ in top.most_common(max_layers)]

    layers: list[dict] = []
    for d in chosen:
        layer_files = [fp for fp in idx.file_paths if fp.startswith(d + "/")]
        key_candidates = sorted(
            layer_files,
            key=lambda fp: (
                -(file_entries[fp] * 5 + file_tables[fp] * 4 + file_codes[fp]),
                fp,
            ),
        )
        key_files = [
            fp for fp in key_candidates
            if (file_entries[fp] or file_tables[fp] or file_codes[fp])
        ][:4]
        if not key_files and key_candidates:
            non_dot = [fp for fp in key_candidates if not Path(fp).name.startswith(".")]
            key_files = (non_dot or key_candidates)[:2]
        layers.append({
            "name": _guess_layer_name(d),
            "role": _guess_layer_role(d, dir_files[d] or idx.dir_file_count(d), dir_entries[d], dir_tables[d]),
            "dirs": [d],
            "key_files": key_files,
        })
    return layers


def extract_domains(idx: wiki.GraphIndex, max_domains: int = 5, max_tables_per_domain: int = 12) -> list[dict]:
    """Cluster non-<dynamic> tables into clean domains with verified key files."""
    tables = [
        (ti, trow) for ti, trow in enumerate(idx.data.get("table", []))
        if trow[0] != "<dynamic>"
    ]
    if not tables:
        return []

    def group_key(trow: list) -> str:
        tname = trow[0]
        if "_" in tname:
            prefix = tname.split("_", 1)[0].lower()
            if len(prefix) >= 2:
                return prefix
        fp = idx.file_path(trow[2])
        if fp and "/" in fp:
            parts = fp.split("/")
            return parts[1] if len(parts) >= 3 else parts[0]
        return "core"

    buckets: dict[str, list[tuple[int, list]]] = defaultdict(list)
    for item in tables:
        buckets[group_key(item[1])].append(item)

    # Sort groups by total entry touches (or table count)
    def bucket_score(items: list[tuple[int, list]]) -> tuple[int, int]:
        touches = sum(idx.table_stats(ti)["entries"] for ti, _ in items)
        return (touches, len(items))

    # Merge singletons or excess groups into "other"
    big = [(k, v) for k, v in buckets.items() if len(v) >= 2]
    small = [item for k, v in buckets.items() if len(v) < 2 for item in v]
    big.sort(key=lambda kv: bucket_score(kv[1]), reverse=True)

    final_groups: list[tuple[str, list[tuple[int, list]]]] = []
    if len(tables) <= 4:
        final_groups.append(("核心数据模型", tables))
    else:
        keep_n = max_domains - (1 if small or len(big) >= max_domains else 0)
        keep_n = max(1, keep_n)
        for k, v in big[:keep_n]:
            final_groups.append((f"{k} 域", v))
        leftover = [item for _, v in big[keep_n:] for item in v] + small
        if leftover:
            final_groups.append(("其他业务与系统表", leftover))

    domains: list[dict] = []
    for dname, items in final_groups:
        ranked_items = sorted(
            items,
            key=lambda it: (-idx.table_stats(it[0])["entries"], -idx.table_stats(it[0])["reqs"], it[1][0]),
        )
        shown = ranked_items[:max_tables_per_domain]
        t_names = [it[1][0] for it in shown]
        file_counter: Counter = Counter()
        for _, trow in shown:
            fp = idx.file_path(trow[2])
            if fp and fp in idx.file_set:
                file_counter[fp] += 1
        key_files = [fp for fp, _ in file_counter.most_common(3)]
        sample_labels = "、".join(idx.biz_name(t)[0] for t in t_names[:4])
        extra = f"（本域共 {len(items)} 张表，卡片展示关联入口最多的 {len(shown)} 张）" if len(items) > len(shown) else ""
        domains.append({
            "name": dname,
            "desc": f"包含 {sample_labels} 等数据表{extra}，由静态图谱按命名与模型目录聚类。",
            "tables": t_names,
            "key_files": key_files,
        })
    return domains


def _url_prefix(path: str) -> str:
    clean = path.replace("/<dynamic>", "/").strip("/")
    segs = [s for s in clean.split("/") if s and not s.startswith(("{", "<"))]
    return "/".join(segs[:2]) if len(segs) >= 2 else (segs[0] if segs else "/")


def select_featured_chains(idx: wiki.GraphIndex, max_chains: int = 4) -> list[dict]:
    """Select up to 4 diverse entries guaranteed to satisfy handlers[0]['way'] == 'handler'."""
    candidates: list[tuple[tuple, int, list, dict]] = []
    for ei, erow in enumerate(idx.data.get("entry", [])):
        info = idx.entry_chain(ei)
        if not info["handlers"] or info["handlers"][0]["way"] != "handler":
            continue
        h0 = info["handlers"][0]
        is_non_http = 1 if erow[2] != "http" else 0
        score = (
            len(info["writes"]) * 4
            + len(info["reads"]) * 2
            + len(h0["calls"])
            + is_non_http * 3
        )
        candidates.append(((-is_non_http, -score, erow[0]), ei, erow, info))

    # Pick top diverse HTTP entries plus up to 1 non-HTTP command/task if present
    http_cands = [c for c in candidates if c[2][2] == "http"]
    other_cands = [c for c in candidates if c[2][2] != "http"]
    http_cands.sort(key=lambda c: (c[0][1], c[0][2]))
    other_cands.sort(key=lambda c: (c[0][1], c[0][2]))

    selected: list[tuple[int, list, dict]] = []
    seen_handlers: set[str] = set()
    seen_prefixes: set[str] = set()

    def try_add(pool: list, require_new_prefix: bool) -> None:
        for _, ei, erow, info in pool:
            if len(selected) >= max_chains:
                return
            hname = info["handlers"][0]["name"]
            if hname in seen_handlers:
                continue
            pref = _url_prefix(erow[0]) if erow[2] == "http" else erow[2]
            if require_new_prefix and pref in seen_prefixes:
                continue
            seen_handlers.add(hname)
            seen_prefixes.add(pref)
            selected.append((ei, erow, info))

    if other_cands:
        try_add(other_cands[:5], False)
    # Keep at most 1 non-HTTP first, then fill with diverse HTTP entries
    selected = selected[:1]
    try_add(http_cands, True)
    if len(selected) < max_chains:
        try_add(http_cands, False)
    if len(selected) < max_chains:
        try_add(other_cands, False)

    out: list[dict] = []
    for _, erow, info in selected[:max_chains]:
        h0 = info["handlers"][0]
        entry_disp = wiki._entry_label(erow)
        kind_cn = wiki.ENTRY_KIND_LABEL.get(erow[2], erow[2])
        w_names = [t for t, _ in info["writes"][:3]]
        r_names = [t for t, _ in info["reads"][:3] if t not in w_names]
        rw_parts = []
        if w_names:
            rw_parts.append("写入 " + "、".join(w_names))
        if r_names:
            rw_parts.append("读取 " + "、".join(r_names))
        rw_text = "，".join(rw_parts) if rw_parts else "静态图谱未检出直接数据表读写"
        short_lbl = re.sub(r"/{2,}", "/", wiki._short_entry(erow, 28))
        out.append({
            "entry_id": erow[7],
            "title": f"{kind_cn}：{short_lbl}",
            "summary": f"由 {h0['name']} 处理，沿静态调用链展开；{rw_text}。",
            "impact": (
                f"修改 {h0['name']} 或 {entry_disp} 时，请重点核对"
                + (f"受影响数据表（{'、'.join(w_names + r_names)}）及下游调用方。" if (w_names or r_names) else "调用该入口的上游页面与测试覆盖。")
            ),
        })
    return out


def _is_clean_table_name(name: str) -> bool:
    return name != "<dynamic>" and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name))


def extract_risk_notes(idx: wiki.GraphIndex) -> list[dict]:
    """Produce up to 3 grounded risk notes referencing strictly verified files and tables."""
    notes: list[dict] = []

    # Note 1: highest fan-in tables
    all_tables = [
        (idx.table_stats(ti)["entries"], ti, trow)
        for ti, trow in enumerate(idx.data.get("table", []))
        if trow[0] != "<dynamic>"
    ]
    clean_tables = [t for t in all_tables if _is_clean_table_name(t[2][0])]
    tables = clean_tables or all_tables
    tables.sort(key=lambda x: (-x[0], x[2][0]))
    if tables:
        top_t = tables[:3]
        t_names = [t[2][0] for t in top_t]
        t_files = []
        for _, _, trow in top_t:
            fp = idx.file_path(trow[2])
            if fp and fp in idx.file_set and fp not in t_files:
                t_files.append(fp)
        notes.append({
            "title": f"高频关联核心表：{' / '.join(t_names[:2])}",
            "body": (
                f"静态图谱显示 {t_names[0]} 等表被最多入口读写（最高 {top_t[0][0]} 个入口）。"
                "调整字段、约束或查询逻辑前，应先沿图谱反查所有关联接口与任务。"
            ),
            "files": t_files[:2],
            "tables": t_names,
        })

    # Note 2: most frequently changed files
    hot_files = idx.top_changed_files(limit=3)
    if hot_files:
        hf_paths = [h["path"] for h in hot_files if h["path"] in idx.file_set]
        if hf_paths:
            notes.append({
                "title": f"高频变更文件：{hf_paths[0]}",
                "body": (
                    f"历史提交中 {hf_paths[0]} 关联了 {hot_files[0]['reqs']} 个 PR/issue，"
                    "是改动冲突与回归风险最集中的代码位置之一。"
                ),
                "files": hf_paths[:2],
                "tables": [],
            })

    # Note 3: unknown / dynamic boundaries & busiest entry file
    entry_files = Counter(idx.file_path(e[4]) for e in idx.data.get("entry", []) if idx.file_path(e[4]) in idx.file_set)
    busiest = [fp for fp, _ in entry_files.most_common(1)]
    unknown_cnt = len(idx.data.get("unknown", []))
    notes.append({
        "title": f"静态分析边界（{unknown_cnt} 处未知/动态）",
        "body": (
            f"本提交共记录 {unknown_cnt} 处动态或未解析关系。"
            "未连线不代表没有依赖；涉及反射、动态路由或跨服务调用时需人工核对源码与测试。"
        ),
        "files": busiest,
        "tables": [],
    })
    return notes[:3]


def build_agent_prompts(idx: wiki.GraphIndex, domains: list[dict], chains: list[dict], notes: list[dict]) -> list[str]:
    prompts: list[str] = []
    if notes and notes[0].get("tables"):
        t0 = notes[0]["tables"][0]
        prompts.append(f"请结合 {idx.name} 的图谱，排查如果修改数据表 {t0} 的结构，哪些入口和下游函数会受影响？")
    if chains:
        prompts.append(f"请沿着入口 {chains[0]['entry_id']} 的调用链，列出所有确定与可能读写的数据表及关键源码位置。")
    hot = idx.top_changed_files(limit=1)
    if hot:
        prompts.append(f"请分析 {hot[0]['path']} 的历史变更波及面，并给下次改动列出必须回归的接口与测试范围。")
    if len(prompts) < 3 and domains:
        prompts.append(f"请梳理 {idx.name} 中「{domains[0]['name']}」涉及的核心数据表与主要对外入口。")
    return prompts[:3]


def build_draft_overlay(graph: dict, about: list[str] | None = None) -> dict:
    """Build a deterministic, strictly verified Wiki overlay from a packed graph."""
    idx = wiki.GraphIndex(graph)
    about = about or ["", ""]
    short_about = about[0] or idx.name
    long_about = about[1] or short_about
    fw_text = "、".join(idx.frameworks[:3]) or "、".join(graph.get("languages", [])[:3]) or "多语言"
    tagline = f"{short_about}（{fw_text}）"

    layers = extract_layers(idx)
    domains = extract_domains(idx)
    chains = select_featured_chains(idx)
    risks = extract_risk_notes(idx)
    prompts = build_agent_prompts(idx, domains, chains, risks)

    top_dom_text = "、".join(d["name"] for d in domains[:3]) or "核心业务"
    how = [
        f"系统共识别出 {idx.counts['entry']} 个入口（以 {fw_text} 为主），{idx.counts['code']} 个函数/类与 {idx.counts['table']} 张数据表，构成 {idx.total_edges:,} 条静态关系边。",
        f"代码主要分布在 {'、'.join(layer['dirs'][0] for layer in layers[:3])} 等目录，按职责划分为 {len(layers)} 个架构层级。",
    ]
    if domains:
        how.append(f"数据模型按命名与定义目录聚为 {len(domains)} 个主题域（如 {top_dom_text}），便于从业务视角定位关键表。")
    if chains:
        how.append(f"本页精选 {len(chains)} 条代表性调用链，标注实线确定边与虚线可能边，并将 {len(idx.data.get('unknown', []))} 处动态边界单独列出。")

    overlay = {
        "project": idx.name,
        "repo_slug": _repo_slug(idx.url),
        "source": "draft",
        "tagline": tagline,
        "overview": {
            "summary": long_about,
            "how_it_works": how,
            "readers": [
                {
                    "role": "产品 / 业务梳理",
                    "desc": "先看业务对象与数据模型，快速把握系统有哪些核心表和主题域。",
                    "target": "#section-models",
                },
                {
                    "role": "前后端开发",
                    "desc": "查看分层架构、三维关系图与精选调用链，改代码前核对读写表。",
                    "target": "#section-chains",
                },
                {
                    "role": "测试 / 维护者",
                    "desc": "查看历史演化热点、高频变更文件与静态分析边界，明确回归范围。",
                    "target": "#section-evolution",
                },
            ],
        },
        "architecture": {
            "summary": f"以下分层由静态图谱按代码目录与入口/模型密度自动识别，覆盖 {len(layers)} 个主要层级（引用已在构建期核验）。",
            "layers": layers,
        },
        "domains": domains,
        "featured_chains": chains,
        "risk_notes": risks,
        "agent_prompts": prompts,
    }
    wiki.verify_overlay(graph, overlay)
    return overlay


def build_evidence_pack(idx: wiki.GraphIndex, draft: dict) -> dict:
    """Compact structured context passed to an LLM for narrative polishing."""
    chain_details = []
    for c in draft.get("featured_chains", []):
        eid = c["entry_id"]
        if eid not in idx.entry_by_id:
            continue
        ei, erow = idx.entry_by_id[eid]
        info = idx.entry_chain(ei)
        chain_details.append({
            "entry_id": eid,
            "entry_label": wiki._entry_label(erow),
            "handler": info["handlers"][0]["name"] if info["handlers"] else "",
            "calls": [x["name"] for x in info["handlers"][0]["calls"][:5]] if info["handlers"] else [],
            "writes": [t for t, _ in info["writes"][:6]],
            "reads": [t for t, _ in info["reads"][:6]],
        })
    return {
        "project": idx.name,
        "repo_slug": draft["repo_slug"],
        "commit": idx.commit,
        "languages": idx.data.get("languages", []),
        "frameworks": idx.frameworks,
        "counts": idx.counts,
        "top_prs": idx.top_prs(8),
        "top_changed_files": idx.top_changed_files(8),
        "chains": chain_details,
        "draft": draft,
    }


def estimate_cost(pack: dict) -> dict:
    """Estimate input/output tokens and rough USD cost for polishing one repo."""
    raw = json.dumps(pack, ensure_ascii=False)
    input_tokens = max(500, int(len(raw) / 3.2))
    output_tokens = 3500
    # Economy tier (~DeepSeek/Gemini Flash); flagship tier (~Claude Sonnet/Gemini Pro)
    economy = round(min(0.12, max(0.03, input_tokens * 0.000001 + output_tokens * 0.000004)), 4)
    flagship = round(min(0.80, max(0.30, input_tokens * 0.000003 + output_tokens * 0.000015)), 4)
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "economy_usd": economy,
        "flagship_usd": flagship,
    }


def _validate_handler_invariant(graph: dict, overlay: dict) -> None:
    idx = wiki.GraphIndex(graph)
    for chain in overlay.get("featured_chains", []):
        eid = chain["entry_id"]
        ei, _ = idx.entry_by_id[eid]
        info = idx.entry_chain(ei)
        if not info["handlers"] or info["handlers"][0]["way"] != "handler":
            raise ValueError(f"featured_chain '{eid}' does not have a primary handler (way == 'handler')")


def _call_openai_compatible(base_url: str, api_key: str, model: str, messages: list[dict]) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
    return payload["choices"][0]["message"]["content"]


def polish_with_llm(
    graph: dict,
    draft: dict,
    *,
    base_url: str,
    model: str,
    api_key: str,
    fallback_draft: bool = False,
) -> dict:
    """Polish narrative prose via OpenAI-compatible LLM with strict citation checks."""
    idx = wiki.GraphIndex(graph)
    pack = build_evidence_pack(idx, draft)
    system = (
        "你是资深软件架构文档编辑。请基于输入的静态图谱证据包与 draft JSON，"
        "用准确克制的中文润色 tagline、overview、architecture.layers[].role、domains[].name/desc、"
        "featured_chains[].title/summary/impact、risk_notes[].title/body 与 agent_prompts。"
        "严格禁止修改或虚构 dirs、key_files、files、tables、entry_id、project、repo_slug。"
        "输出必须是合法 JSON 对象，字段结构与 draft 完全一致，并将 source 设为 \"llm\"。"
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(pack, ensure_ascii=False)},
    ]
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            raw = _call_openai_compatible(base_url, api_key, model, messages)
            candidate = json.loads(raw)
            candidate["project"] = draft["project"]
            candidate["repo_slug"] = draft["repo_slug"]
            candidate["source"] = "llm"
            wiki.verify_overlay(graph, candidate)
            _validate_handler_invariant(graph, candidate)
            return candidate
        except (ValueError, KeyError, json.JSONDecodeError, RuntimeError) as exc:
            last_err = exc
            if attempt == 0:
                messages.append({
                    "role": "user",
                    "content": f"上一次输出未通过静态核验：{exc}。请保留 draft 中全部 dirs/key_files/files/tables/entry_id 原样不变，仅重新输出合法 JSON。",
                })
    if fallback_draft:
        return draft
    raise ValueError(f"LLM polish failed verification for {idx.name}: {last_err}")


def _write_overlay(path: Path, overlay: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(overlay, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate and verify /wiki/ overlays from site/graph/*.json.")
    ap.add_argument("--project", action="append", default=[], help="Project name(s) in site/graph/")
    ap.add_argument("--all", action="store_true", help="Process every project in site/graph/")
    ap.add_argument("--skip-existing", action="store_true", help="Skip projects that already have site/wiki/<name>.json")
    ap.add_argument("--overwrite", action="store_true", help="Overwrite existing overlays (including the written ones)")
    ap.add_argument("--mode", choices=("draft", "llm"), default="draft")
    ap.add_argument("--base-url", default=os.environ.get("WIKI_LLM_BASE_URL", "https://api.openai.com/v1"))
    ap.add_argument("--model", default=os.environ.get("WIKI_LLM_MODEL", "gpt-4.1-mini"))
    ap.add_argument("--api-key-env", default="WIKI_LLM_API_KEY")
    ap.add_argument("--fallback-draft", action="store_true")
    ap.add_argument("--emit-prompt", action="store_true", help="Print structured evidence pack & cost estimate")
    ap.add_argument("--verify-all", action="store_true", help="Verify every overlay in site/wiki/*.json")
    args = ap.parse_args(argv)

    projects = knowledge.load()
    by_name = {p["name"]: p for p in projects}
    about_path = knowledge.DATA / "about.json"
    about_map = json.loads(about_path.read_text(encoding="utf-8")) if about_path.exists() else {}

    if args.verify_all:
        overlays = wiki.load_overlays()
        if not overlays:
            print("没有找到任何 site/wiki/*.json 覆盖层。", file=sys.stderr)
            return 1
        for ov in overlays:
            pname = ov["project"]
            if pname not in by_name:
                raise SystemExit(f"缺失图谱文件：site/graph/{pname}.json")
            verif = wiki.verify_overlay(by_name[pname], ov)
            _validate_handler_invariant(by_name[pname], ov)
            print(f"OK {pname:28s} source={wiki.overlay_source(ov):7s} verified={verif['passed']}/{verif['total']} (dirs={verif['dirs']} files={verif['files']} tables={verif['tables']} entries={verif['entries']})")
        print(f"全部通过：{len(overlays)}/{len(overlays)} 个百科覆盖层。")
        return 0

    targets = list(by_name.keys()) if args.all else args.project
    if not targets:
        ap.error("请指定 --project <name>、--all 或 --verify-all")

    for name in targets:
        if name not in by_name:
            raise SystemExit(f"未在 site/graph/ 中找到项目：{name}")
        graph = by_name[name]
        out_path = wiki.WIKI_DIR / f"{name}.json"
        if args.emit_prompt:
            draft = build_draft_overlay(graph, about_map.get(name))
            pack = build_evidence_pack(wiki.GraphIndex(graph), draft)
            cost = estimate_cost(pack)
            print(json.dumps({"cost": cost, "evidence": pack}, ensure_ascii=False, indent=2))
            continue
        if out_path.exists():
            existing = json.loads(out_path.read_text(encoding="utf-8"))
            if args.skip_existing or (wiki.overlay_source(existing) in wiki.WRITTEN and not args.overwrite):
                print(f"SKIP {name}（已存在：{out_path.name}）")
                continue

        draft = build_draft_overlay(graph, about_map.get(name))
        if args.mode == "llm":
            api_key = os.environ.get(args.api_key_env) or os.environ.get("OPENAI_API_KEY", "")
            if not api_key:
                if args.fallback_draft:
                    print(f"WARN {name}：未设置 {args.api_key_env} / OPENAI_API_KEY，回退为 draft", file=sys.stderr)
                    overlay = draft
                else:
                    raise SystemExit(f"缺少 API Key：请设置环境变量 {args.api_key_env} 或 OPENAI_API_KEY")
            else:
                overlay = polish_with_llm(
                    graph,
                    draft,
                    base_url=args.base_url,
                    model=args.model,
                    api_key=api_key,
                    fallback_draft=args.fallback_draft,
                )
        else:
            overlay = draft

        verif = wiki.verify_overlay(graph, overlay)
        _validate_handler_invariant(graph, overlay)
        _write_overlay(out_path, overlay)
        print(f"WRITE {name:28s} source={overlay['source']:5s} verified={verif['passed']}/{verif['total']} -> {out_path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
