#!/usr/bin/env python3
"""Batch planner, isolated builder, and incremental R2 publisher for /wiki/.

Stdlib only (Python 3.10+). Designed for both local smoke runs and GitHub
Actions matrix workflows (.github/workflows/wiki-batch.yml). Never writes into
site/graph/ or site/wiki/ inside the Git checkout.

Usage:
    python3 tools/wiki_batch.py plan --source all --limit 5
    python3 tools/wiki_batch.py build --source site --project linkding --reuse-site-graph --work-dir /tmp/w1
    python3 tools/wiki_batch.py merge-publish --bundles-dir /tmp/bundles --out /tmp/merged --bucket req-code-kb-wiki --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = ROOT / "site"
TOOLS_DIR = ROOT / "tools"
for _p in (str(SITE_DIR), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import knowledge  # noqa: E402
import site_graph  # noqa: E402
import sitegen  # noqa: E402
import wiki  # noqa: E402
import wiki_gen  # noqa: E402
import wiki_r2  # noqa: E402

DEFAULT_CATALOG = TOOLS_DIR / "wiki_catalog.json"


def _now_label() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M CST")


def _normalize_repo(raw: dict) -> dict:
    url = raw["url"].rstrip("/").removesuffix(".git")
    slug = raw.get("repo_slug") or wiki_gen._repo_slug(url)
    return {
        "name": raw["name"],
        "url": url,
        "repo_slug": slug,
        "commit": raw.get("commit", ""),
        "languages": list(raw.get("languages", [])),
        "about": raw.get("about"),
        "enabled": raw.get("enabled", True),
        "origin": raw.get("origin", "catalog"),
    }


def load_catalog(source: str = "all", catalog_path: Path = DEFAULT_CATALOG) -> list[dict]:
    """Load merged candidate repositories from site/graph config and wiki_catalog.json."""
    by_name: dict[str, dict] = {}
    if source in ("all", "site"):
        for item in site_graph.projects():
            norm = _normalize_repo({**item, "origin": "site"})
            by_name[norm["name"]] = norm
    if source in ("all", "catalog") and catalog_path.is_file():
        data = json.loads(catalog_path.read_text(encoding="utf-8"))
        for item in data.get("repos", []):
            if item.get("enabled", True) is False:
                by_name.pop(item.get("name", ""), None)
                continue
            norm = _normalize_repo({**item, "origin": "catalog"})
            if norm["name"] in by_name:
                merged = {**by_name[norm["name"]], **norm}
                if not norm.get("about"):
                    merged["about"] = by_name[norm["name"]].get("about")
                by_name[norm["name"]] = merged
            else:
                by_name[norm["name"]] = norm
    return sorted(by_name.values(), key=lambda r: r["name"].lower())


def _resolve_head_commit(url: str) -> str:
    out = site_graph.run("git", "ls-remote", url, "HEAD")
    first = out.strip().splitlines()[0] if out.strip() else ""
    sha = first.split()[0] if first else ""
    if not sha:
        raise RuntimeError(f"Could not resolve HEAD commit for {url}")
    return sha


def _write_github_output(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for key, val in values.items():
            fh.write(f"{key}={val}\n")


def cmd_plan(args: argparse.Namespace) -> int:
    catalog = load_catalog(args.source, Path(args.catalog))
    wanted = {p.strip() for p in args.projects.split(",") if p.strip()} if args.projects else None
    if wanted is not None:
        missing = sorted(wanted - {r["name"] for r in catalog})
        if missing:
            raise SystemExit(f"未在目录中找到项目：{', '.join(missing)}")
        candidates = [r for r in catalog if r["name"] in wanted]
    else:
        candidates = catalog

    remote_m = wiki_r2.load_json_source(args.remote_manifest) if args.remote_manifest else None
    selected: list[dict] = []
    skipped: list[dict] = []
    unresolved: list[str] = []
    for repo in candidates:
        commit = repo["commit"]
        if args.resolve_head or not commit:
            try:
                commit = _resolve_head_commit(repo["url"])
            except RuntimeError as exc:  # the other projects go on; this one stays as it is
                unresolved.append(repo["name"])
                print(f"::warning::{repo['name']}：查不到最新提交，这次不更新（{exc}）", file=sys.stderr)
                continue
        check = wiki_r2.check_commit(
            remote_m, project=repo["name"], repo_slug=repo["repo_slug"], commit=commit
        )
        if not args.force and check["status"] == "up_to_date":
            skipped.append({"project": repo["name"], "repo_slug": repo["repo_slug"], "commit": commit})
            continue
        selected.append({
            "project": repo["name"],
            "repo_slug": repo["repo_slug"],
            "commit": commit,
            "url": repo["url"],
        })
        if args.limit > 0 and len(selected) >= args.limit:
            break

    plan = {
        "total_candidates": len(candidates),
        "selected": len(selected),
        "skipped_up_to_date": len(skipped),
        "unresolved": unresolved,
        "matrix": selected,
    }
    if args.github_output:
        _write_github_output(
            Path(args.github_output),
            {
                "matrix": json.dumps(selected, ensure_ascii=False, separators=(",", ":")),
                "has_work": "true" if selected else "false",
            },
        )
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    if unresolved and len(unresolved) == len(candidates):
        raise SystemExit("所有项目都查不到最新提交")
    return 0


def _load_or_build_graph(repo: dict, cache_dir: Path, reuse_site_graph: bool, max_files: int) -> dict:
    name = repo["name"]
    site_graph_path = knowledge.DATA / f"{name}.json"
    graph: dict | None = None

    if reuse_site_graph and site_graph_path.is_file():
        cached = json.loads(site_graph_path.read_text(encoding="utf-8"))
        if not repo.get("commit") or cached.get("commit") == repo["commit"]:
            graph = cached

    if graph is None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        clone_dir = cache_dir / name
        commit = repo.get("commit") or _resolve_head_commit(repo["url"])
        proj_cfg = {
            "name": name,
            "url": repo["url"],
            "commit": commit,
            "languages": repo.get("languages", []),
        }
        rows = site_graph.export(proj_cfg, clone_dir)
        graph = site_graph.pack(proj_cfg, rows)
        try:
            graph["license"] = site_graph.license_of(clone_dir)
        except (StopIteration, OSError):
            graph["license"] = ["Unknown", ""]
        graph["libraries"] = [[*k, *v] for k, v in sorted(site_graph.libraries(clone_dir).items())]

    names_path = knowledge.DATA / "names" / f"{name}.json"
    if names_path.is_file() and "names" not in graph:
        graph["names"] = json.loads(names_path.read_text(encoding="utf-8"))

    file_count = len(graph.get("file", []))
    if max_files > 0 and file_count > max_files:
        raise ValueError(f"Repository {name} has {file_count} files, exceeding max_files={max_files}")
    return graph


def _resolve_about(repo: dict, about_map: dict) -> list[str] | None:
    if repo.get("about"):
        val = repo["about"]
        return val if isinstance(val, list) else [str(val), str(val)]
    return about_map.get(repo["name"])


def _build_overlay_for_repo(
    repo: dict,
    graph: dict,
    about_map: dict,
    args: argparse.Namespace,
) -> dict:
    name = repo["name"]
    existing_path = wiki.WIKI_DIR / f"{name}.json"
    if existing_path.is_file() and not args.overwrite_curated:
        existing = json.loads(existing_path.read_text(encoding="utf-8"))
        if wiki.overlay_source(existing) in wiki.WRITTEN:
            # Written for the commit of site/graph/. At another one, leave out what is gone.
            stored = knowledge.DATA / f"{name}.json"
            pinned = json.loads(stored.read_text(encoding="utf-8"))["commit"] if stored.is_file() else ""
            if graph["commit"] != pinned:
                existing, gone = wiki.prune_overlay(graph, existing)
                if gone:
                    print(f"::warning::{name}：写好的解读里有 {len(gone)} 处在新代码中已不存在，已从页面去掉："
                          + "、".join(gone), file=sys.stderr)
            wiki.verify_overlay(graph, existing)
            wiki_gen._validate_handler_invariant(graph, existing)
            return existing

    draft = wiki_gen.build_draft_overlay(graph, _resolve_about(repo, about_map))
    if args.mode == "llm":
        api_key = os.environ.get(args.api_key_env) or os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            if args.fallback_draft:
                print(f"WARN {name}: missing {args.api_key_env} / OPENAI_API_KEY; falling back to draft", file=sys.stderr)
                overlay = draft
            else:
                raise SystemExit(f"缺少 API Key：请设置环境变量 {args.api_key_env} 或 OPENAI_API_KEY")
        else:
            overlay = wiki_gen.polish_with_llm(
                graph,
                draft,
                base_url=args.base_url_llm,
                model=args.model,
                api_key=api_key,
                fallback_draft=args.fallback_draft,
            )
    else:
        overlay = draft

    wiki.verify_overlay(graph, overlay)
    wiki_gen._validate_handler_invariant(graph, overlay)
    return overlay


def cmd_build(args: argparse.Namespace) -> int:
    catalog = load_catalog(args.source, Path(args.catalog))
    by_name = {r["name"]: r for r in catalog}
    targets = args.project
    if not targets:
        raise SystemExit("请至少指定一个 --project <name>")
    missing = [n for n in targets if n not in by_name]
    if missing:
        raise SystemExit(f"未在目录中找到项目：{', '.join(missing)}")
    if args.commit:
        if len(targets) != 1:
            raise SystemExit("--commit 只能和一个 --project 一起用")
        by_name[targets[0]]["commit"] = args.commit

    work_dir = Path(args.work_dir).resolve()
    overlays_dir = work_dir / "overlays"
    dist_dir = work_dir / "dist"
    bundle_dir = work_dir / "bundle"
    cache_dir = Path(args.cache_dir).resolve() if args.cache_dir else (work_dir / "cache")
    overlays_dir.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)

    about_path = knowledge.DATA / "about.json"
    about_map = json.loads(about_path.read_text(encoding="utf-8")) if about_path.exists() else {}

    all_overlays_map = {ov["project"]: ov for ov in wiki.load_overlays()}
    built_items: list[tuple[dict, dict]] = []
    for name in targets:
        repo = by_name[name]
        graph = _load_or_build_graph(repo, cache_dir, args.reuse_site_graph, args.max_files)
        overlay = _build_overlay_for_repo(repo, graph, about_map, args)
        (overlays_dir / f"{name}.json").write_text(
            json.dumps(overlay, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        all_overlays_map[name] = overlay
        built_items.append((graph, overlay))

    all_overlays = sorted(
        all_overlays_map.values(),
        key=lambda o: (wiki_r2.SOURCE_ORDER.get(wiki.overlay_source(o), 2), o["project"].lower()),
    )
    generated = _now_label()
    manifest_projects: list[dict] = []
    for graph, overlay in built_items:
        entry = wiki.render_single_project(
            graph, overlay, all_overlays, dist_dir, generated, sitegen.render_template, args.base_url
        )
        manifest_projects.append(entry)

    wiki_manifest_path = dist_dir / "wiki" / "manifest.json"
    wiki_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    wiki_manifest_path.write_text(
        json.dumps(
            {
                "generated": generated,
                "base_url": args.base_url.rstrip("/"),
                "count": len(manifest_projects),
                "projects": manifest_projects,
            },
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )

    info = wiki_r2.pack_bundle(
        dist_dir,
        bundle_dir,
        args.base_url,
        overlays_dir=overlays_dir,
        only_projects=set(targets),
    )
    mb = info["totals"]["all_bytes"] / (1024 * 1024)
    print(f"隔离构建完成：{info['count']} 个仓库，{len(info['objects'])} 个对象，约 {mb:.2f} MB -> {bundle_dir}")
    return 0


def _discover_bundles(bundles_dir: Path, exclude_dir: Path) -> list[Path]:
    excluded = exclude_dir.resolve()
    found: list[Path] = []
    for mpath in sorted(bundles_dir.rglob("manifest.json")):
        bdir = mpath.parent.resolve()
        if bdir == excluded or excluded in bdir.parents:
            continue
        try:
            doc = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(doc, dict) and isinstance(doc.get("repos"), list) and isinstance(doc.get("objects"), list):
            found.append(bdir)
    return found


def _render_summary_md(
    bundle_info: dict,
    diff_info: dict,
    bucket: str,
    dry_run: bool,
    bundle_count: int,
) -> str:
    up_mb = diff_info["upload_bytes"] / (1024 * 1024)
    sk_mb = diff_info["skipped_bytes"] / (1024 * 1024)
    mode_label = "dry-run（仅预览）" if dry_run else f"已执行上传至 `{bucket}`"
    lines = [
        "### 码需知代码百科 · R2 批处理汇总",
        "",
        f"- 合并分片数：{bundle_count}",
        f"- 汇总仓库数：{bundle_info['count']}",
        f"- 增量待上传：{len(diff_info['to_upload'])} 个对象（{up_mb:.2f} MB）",
        f"- 跳过未变更：{len(diff_info['skipped'])} 个对象（{sk_mb:.2f} MB）",
        f"- 执行模式：{mode_label}",
        "",
        "| 项目 | 仓库 | 提交 |",
        "| --- | --- | --- |",
    ]
    for repo in bundle_info.get("repos", []):
        lines.append(f"| `{repo['project']}` | `{repo['repo_slug']}` | `{repo['commit'][:7]}` |")
    return "\n".join(lines) + "\n"


def cmd_merge_publish(args: argparse.Namespace) -> int:
    bundles_dir = Path(args.bundles_dir).resolve()
    out_dir = Path(args.out).resolve()
    discovered = _discover_bundles(bundles_dir, out_dir)
    if not discovered:
        raise SystemExit(f"未在 {bundles_dir} 中找到任何分片 manifest.json")

    remote_m = wiki_r2.load_json_source(args.remote_manifest) if args.remote_manifest else None
    remote_wm = wiki_r2.load_json_source(args.remote_wiki_manifest) if args.remote_wiki_manifest else None
    bundle_info = wiki_r2.merge_bundles(
        discovered,
        out_dir,
        existing_manifest=remote_m,
        existing_wiki_manifest=remote_wm,
        base_url=args.base_url,
    )
    diff_info = wiki_r2.diff_bundle(out_dir, remote_m)
    summary_md = _render_summary_md(bundle_info, diff_info, args.bucket, args.dry_run, len(discovered))
    if args.summary_file:
        sp = Path(args.summary_file)
        sp.parent.mkdir(parents=True, exist_ok=True)
        with sp.open("a", encoding="utf-8") as fh:
            fh.write(summary_md)

    cmds = wiki_r2.upload_commands(
        out_dir, args.bucket, tool=args.tool, endpoint_url=args.endpoint_url, remote_manifest=remote_m
    )
    if args.dry_run:
        print(summary_md, end="")
        print(f"# dry-run: 共 {len(cmds)} 条增量上传命令", file=sys.stderr)
        try:
            for cmd in cmds:
                print(shlex.join(cmd))
        except BrokenPipeError:
            return 0
        return 0

    for cmd in cmds:
        subprocess.run(cmd, check=True)
    print(summary_md, end="")
    print(f"发布完成：共上传 {len(cmds)} 个对象 -> {args.bucket}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Batch planner, isolated builder, and R2 publisher for req-code-kb /wiki/.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("plan", help="Select repositories needing rebuild against remote manifest")
    pl.add_argument("--source", choices=("all", "catalog", "site"), default="all")
    pl.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    pl.add_argument("--projects", default="", help="Comma-separated project names")
    pl.add_argument("--limit", type=int, default=0, help="Maximum repos to schedule (0 = unlimited)")
    pl.add_argument("--remote-manifest", default="", help="Remote manifest.json path or URL")
    pl.add_argument("--force", action="store_true", help="Ignore remote commit matches")
    pl.add_argument("--resolve-head", action="store_true", help="Resolve remote HEAD via git ls-remote")
    pl.add_argument("--github-output", default="", help="Write matrix/has_work outputs to file")

    bd = sub.add_parser("build", help="Build isolated graph/wiki/R2 bundle inside --work-dir")
    bd.add_argument("--project", action="append", default=[], help="Project name(s) to build")
    bd.add_argument("--commit", default="", help="Build this commit instead of the pinned one (one --project only)")
    bd.add_argument("--source", choices=("all", "catalog", "site"), default="all")
    bd.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    bd.add_argument("--work-dir", required=True, help="Isolated output directory")
    bd.add_argument("--cache-dir", default="", help="Git clone cache directory")
    bd.add_argument("--mode", choices=("draft", "llm"), default="draft")
    bd.add_argument("--fallback-draft", action="store_true")
    bd.add_argument("--overwrite-curated", action="store_true")
    bd.add_argument("--reuse-site-graph", action="store_true")
    bd.add_argument("--max-files", type=int, default=15000)
    bd.add_argument("--base-url", default="https://req-code-kb.pages.dev")
    bd.add_argument("--base-url-llm", default=os.environ.get("WIKI_LLM_BASE_URL", "https://api.openai.com/v1"))
    bd.add_argument("--model", default=os.environ.get("WIKI_LLM_MODEL", "gpt-4.1-mini"))
    bd.add_argument("--api-key-env", default="WIKI_LLM_API_KEY")

    mp = sub.add_parser("merge-publish", help="Merge partial bundles and incrementally upload to R2")
    mp.add_argument("--bundles-dir", required=True, help="Directory holding partial bundle subdirectories")
    mp.add_argument("--out", required=True, help="Merged bundle output directory")
    mp.add_argument("--bucket", required=True, help="R2 bucket name")
    mp.add_argument("--tool", choices=("wrangler", "aws"), default="wrangler")
    mp.add_argument("--endpoint-url", default="")
    mp.add_argument("--remote-manifest", default="", help="Remote manifest.json path or URL")
    mp.add_argument("--remote-wiki-manifest", default="", help="Remote wiki-manifest.json path or URL")
    mp.add_argument("--base-url", default="https://req-code-kb.pages.dev")
    mp.add_argument("--dry-run", action="store_true")
    mp.add_argument("--summary-file", default="", help="Append Markdown summary table to file")

    args = ap.parse_args(argv)
    if args.cmd == "plan":
        return cmd_plan(args)
    if args.cmd == "build":
        return cmd_build(args)
    return cmd_merge_publish(args)


if __name__ == "__main__":
    raise SystemExit(main())
