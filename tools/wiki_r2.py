#!/usr/bin/env python3
"""Package, merge, diff, and upload /wiki/ and /graph/ artifacts for Cloudflare R2.

Stdlib only (Python 3.10+). Generates commit-addressed bundles with O(1)
mutable pointers and atomic SHA-256 incremental upload commands for ``wrangler``
or ``aws`` S3-compatible CLI.

Layout inside bundle directory:
    manifest.json
    wiki-manifest.json
    projects/<project>.json
    repos/<owner>/<repo>/latest.json
    repos/<owner>/<repo>/<commit>/graph.json
    repos/<owner>/<repo>/<commit>/wiki.json
    repos/<owner>/<repo>/<commit>/index.html
    repos/<owner>/<repo>/<commit>/llms.txt

Usage:
    python3 tools/wiki_r2.py pack --site-dist /tmp/preview --out /tmp/r2-bundle
    python3 tools/wiki_r2.py diff --bundle /tmp/r2-bundle --remote-manifest https://.../manifest.json
    python3 tools/wiki_r2.py upload --bundle /tmp/r2-bundle --bucket req-code-kb-wiki --dry-run
    python3 tools/wiki_r2.py check-commit --remote-manifest /tmp/r2-bundle/manifest.json --project linkding --commit <sha>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
MUTABLE_CACHE = "public, max-age=300"

SOURCE_ORDER = {"curated": 0, "llm": 1, "draft": 2}
CONTENT_TYPES = {
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def is_mutable_key(key: str) -> bool:
    """Return True for pointers and global manifests that change across commits."""
    return (
        key in ("manifest.json", "wiki-manifest.json")
        or key.endswith("/latest.json")
        or key.startswith("projects/")
    )


def _upload_tier(key: str) -> tuple[int, str]:
    """Atomic upload ordering: immutable -> pointers -> wiki-manifest -> manifest."""
    if key == "manifest.json":
        return (3, key)
    if key == "wiki-manifest.json":
        return (2, key)
    if key.endswith("/latest.json") or key.startswith("projects/"):
        return (1, key)
    return (0, key)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, data: dict) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def _file_record(path: Path, rel_key: str) -> dict:
    return {
        "key": rel_key,
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "content_type": CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream"),
        "cache_control": MUTABLE_CACHE if is_mutable_key(rel_key) else IMMUTABLE_CACHE,
    }


def _copy_record(src: Path, dst: Path, rel_key: str) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return _file_record(dst, rel_key)


def _sort_wiki_projects(items: list[dict]) -> list[dict]:
    return sorted(
        items,
        key=lambda p: (SOURCE_ORDER.get(p.get("source", "draft"), 2), p.get("project", "").lower()),
    )


def load_json_source(ref: str | Path | None, *, optional: bool = True) -> dict | None:
    """Load JSON from a local file path or http(s) URL."""
    if not ref:
        return None
    text = str(ref)
    if text.startswith(("http://", "https://")):
        req = urllib.request.Request(text, headers={"User-Agent": "req-code-kb-wiki-r2/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if optional and exc.code == 404:
                return None
            raise
    path = Path(text)
    if not path.is_file():
        if optional:
            return None
        raise FileNotFoundError(f"JSON source not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _compute_totals(objects: list[dict], repos_index: list[dict]) -> dict:
    """Compute byte totals across active commit-addressed artifacts."""
    obj_by_key = {o["key"]: o for o in objects}
    totals = {"graph_bytes": 0, "wiki_html_bytes": 0, "wiki_json_bytes": 0, "llms_bytes": 0}
    for repo in repos_index:
        prefix = f"repos/{repo['repo_slug']}/{repo['commit']}"
        totals["graph_bytes"] += obj_by_key.get(f"{prefix}/graph.json", {}).get("bytes", 0)
        totals["wiki_json_bytes"] += obj_by_key.get(f"{prefix}/wiki.json", {}).get("bytes", 0)
        totals["wiki_html_bytes"] += obj_by_key.get(f"{prefix}/index.html", {}).get("bytes", 0)
        totals["llms_bytes"] += obj_by_key.get(f"{prefix}/llms.txt", {}).get("bytes", 0)
    totals["all_bytes"] = sum(totals.values())
    return totals


def _merge_preserved_entries(
    replaced_projects: set[str],
    replaced_slugs: set[str],
    objects_by_key: dict[str, dict],
    repos_by_project: dict[str, dict],
    wiki_projects_by_name: dict[str, dict],
    existing_manifest: dict | None,
    existing_wiki_manifest: dict | None,
) -> None:
    """Retain untouched remote entries while letting newly packed projects win."""
    if existing_manifest:
        for repo in existing_manifest.get("repos", []):
            pname = repo.get("project", "")
            slug = repo.get("repo_slug", "")
            if pname in replaced_projects or slug in replaced_slugs:
                continue
            repos_by_project.setdefault(pname, repo)

        for obj in existing_manifest.get("objects", []):
            key = obj.get("key", "")
            if not key or key in ("manifest.json", "wiki-manifest.json"):
                continue
            if key in objects_by_key:
                continue
            if key.startswith("projects/") and key.removeprefix("projects/").removesuffix(".json") in replaced_projects:
                continue
            if key.startswith("repos/"):
                parts = key.split("/")
                if len(parts) >= 3 and f"{parts[1]}/{parts[2]}" in replaced_slugs:
                    continue
            preserved = dict(obj)
            preserved["preserved"] = True
            objects_by_key[key] = preserved

    if existing_wiki_manifest:
        for item in existing_wiki_manifest.get("projects", []):
            pname = item.get("project", "")
            if pname in replaced_projects:
                continue
            wiki_projects_by_name.setdefault(pname, item)


def _finalize_bundle(
    out_dir: Path,
    generated: str,
    resolved_base: str,
    objects_by_key: dict[str, dict],
    repos_by_project: dict[str, dict],
    wiki_projects_by_name: dict[str, dict],
) -> dict:
    sorted_wiki_projects = _sort_wiki_projects(list(wiki_projects_by_name.values()))
    wiki_manifest_doc = {
        "generated": generated,
        "base_url": resolved_base,
        "count": len(sorted_wiki_projects),
        "projects": sorted_wiki_projects,
    }
    wiki_manifest_path = out_dir / "wiki-manifest.json"
    _write_json(wiki_manifest_path, wiki_manifest_doc)
    objects_by_key["wiki-manifest.json"] = _file_record(wiki_manifest_path, "wiki-manifest.json")

    repos_index = sorted(repos_by_project.values(), key=lambda r: r.get("project", "").lower())
    objects = sorted(objects_by_key.values(), key=lambda o: (_upload_tier(o["key"]), o["key"]))
    bundle_manifest = {
        "generated": generated,
        "base_url": resolved_base,
        "count": len(repos_index),
        "totals": _compute_totals(objects, repos_index),
        "repos": repos_index,
        "objects": objects,
    }
    _write_json(out_dir / "manifest.json", bundle_manifest)
    return bundle_manifest


def pack_bundle(
    site_dist: Path,
    out_dir: Path,
    base_url: str = "",
    *,
    overlays_dir: Path | None = None,
    only_projects: set[str] | None = None,
    existing_manifest: dict | None = None,
    existing_wiki_manifest: dict | None = None,
) -> dict:
    """Package built static wiki/graph assets into a commit-addressed R2 bundle."""
    wiki_manifest_path = site_dist / "wiki" / "manifest.json"
    if not wiki_manifest_path.is_file():
        raise FileNotFoundError(f"Missing {wiki_manifest_path}; run site/sitegen.py first.")

    wiki_manifest = json.loads(wiki_manifest_path.read_text(encoding="utf-8"))
    resolved_base = (base_url or wiki_manifest.get("base_url") or "https://req-code-kb.pages.dev").rstrip("/")
    ov_root = overlays_dir or (ROOT / "site" / "wiki")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    selected = [
        entry for entry in wiki_manifest["projects"]
        if only_projects is None or entry["project"] in only_projects
    ]
    if only_projects is not None:
        missing = sorted(only_projects - {e["project"] for e in selected})
        if missing:
            raise KeyError(f"Projects missing from {wiki_manifest_path}: {', '.join(missing)}")

    objects_by_key: dict[str, dict] = {}
    repos_by_project: dict[str, dict] = {}
    wiki_projects_by_name: dict[str, dict] = {}
    replaced_projects: set[str] = set()
    replaced_slugs: set[str] = set()

    for entry in selected:
        name = entry["project"]
        slug = entry["repo_slug"]
        commit = entry["commit"]
        prefix = f"repos/{slug}/{commit}"
        replaced_projects.add(name)
        replaced_slugs.add(slug)

        src_graph = site_dist / entry["graph_path"]
        src_html = site_dist / entry["wiki_path"]
        src_llms = site_dist / entry["llms_path"]
        src_overlay = ov_root / f"{name}.json"

        for label, p in (("graph", src_graph), ("html", src_html), ("llms", src_llms), ("overlay", src_overlay)):
            if not p.is_file():
                raise FileNotFoundError(f"Missing {label} artifact for {name}: {p}")

        r_graph = _copy_record(src_graph, out_dir / prefix / "graph.json", f"{prefix}/graph.json")
        r_wiki = _copy_record(src_overlay, out_dir / prefix / "wiki.json", f"{prefix}/wiki.json")
        r_html = _copy_record(src_html, out_dir / prefix / "index.html", f"{prefix}/index.html")
        r_llms = _copy_record(src_llms, out_dir / prefix / "llms.txt", f"{prefix}/llms.txt")
        for rec in (r_graph, r_wiki, r_html, r_llms):
            objects_by_key[rec["key"]] = rec

        pointer_doc = {
            "project": name,
            "repo_slug": slug,
            "url": entry.get("url", ""),
            "commit": commit,
            "date": entry["date"],
            "license": entry["license"],
            "languages": entry.get("languages", []),
            "frameworks": entry.get("frameworks", []),
            "source": entry["source"],
            "tagline": entry["tagline"],
            "counts": entry["counts"],
            "verified": entry["verified"],
            "artifacts": {
                "graph": r_graph["key"],
                "wiki_json": r_wiki["key"],
                "wiki_html": r_html["key"],
                "llms_txt": r_llms["key"],
            },
        }
        latest_key = f"repos/{slug}/latest.json"
        latest_path = out_dir / latest_key
        _write_json(latest_path, pointer_doc)
        objects_by_key[latest_key] = _file_record(latest_path, latest_key)

        project_key = f"projects/{name}.json"
        project_path = out_dir / project_key
        _write_json(project_path, pointer_doc)
        objects_by_key[project_key] = _file_record(project_path, project_key)

        repos_by_project[name] = {
            "project": name,
            "repo_slug": slug,
            "commit": commit,
            "latest_key": latest_key,
            "project_key": project_key,
            "wiki_key": r_html["key"],
        }
        wiki_projects_by_name[name] = dict(entry)

    _merge_preserved_entries(
        replaced_projects, replaced_slugs,
        objects_by_key, repos_by_project, wiki_projects_by_name,
        existing_manifest, existing_wiki_manifest,
    )
    return _finalize_bundle(
        out_dir, wiki_manifest["generated"], resolved_base,
        objects_by_key, repos_by_project, wiki_projects_by_name,
    )


def merge_bundles(
    bundle_dirs: list[Path],
    out_dir: Path,
    *,
    existing_manifest: dict | None = None,
    existing_wiki_manifest: dict | None = None,
    base_url: str = "",
) -> dict:
    """Merge multiple partial R2 bundles into one unified publishable bundle."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    objects_by_key: dict[str, dict] = {}
    repos_by_project: dict[str, dict] = {}
    wiki_projects_by_name: dict[str, dict] = {}
    replaced_projects: set[str] = set()
    replaced_slugs: set[str] = set()
    generated = ""
    resolved_base = base_url.rstrip("/")

    for bdir in bundle_dirs:
        mpath = bdir / "manifest.json"
        if not mpath.is_file():
            raise FileNotFoundError(f"Missing bundle manifest: {mpath}")
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        generated = max(generated, manifest.get("generated", ""))
        if not resolved_base:
            resolved_base = (manifest.get("base_url") or "").rstrip("/")

        for repo in manifest.get("repos", []):
            pname = repo["project"]
            slug = repo["repo_slug"]
            replaced_projects.add(pname)
            replaced_slugs.add(slug)
            repos_by_project[pname] = dict(repo)

        for obj in manifest.get("objects", []):
            key = obj["key"]
            if key in ("manifest.json", "wiki-manifest.json") or obj.get("preserved"):
                continue
            src = bdir / key
            if not src.is_file():
                continue
            objects_by_key[key] = _copy_record(src, out_dir / key, key)

        wm_path = bdir / "wiki-manifest.json"
        if wm_path.is_file():
            wm = json.loads(wm_path.read_text(encoding="utf-8"))
            for item in wm.get("projects", []):
                if item.get("project") in replaced_projects:
                    wiki_projects_by_name[item["project"]] = dict(item)

    if not generated and existing_manifest:
        generated = existing_manifest.get("generated", "")
    if not resolved_base:
        resolved_base = (
            (existing_manifest or {}).get("base_url")
            or (existing_wiki_manifest or {}).get("base_url")
            or "https://req-code-kb.pages.dev"
        ).rstrip("/")

    _merge_preserved_entries(
        replaced_projects, replaced_slugs,
        objects_by_key, repos_by_project, wiki_projects_by_name,
        existing_manifest, existing_wiki_manifest,
    )
    return _finalize_bundle(
        out_dir, generated, resolved_base,
        objects_by_key, repos_by_project, wiki_projects_by_name,
    )


def diff_bundle(bundle_dir: Path, remote_manifest: dict | None = None) -> dict:
    """Compare local bundle files with a remote manifest and order uploads atomically."""
    manifest_path = bundle_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    remote_sha: dict[str, str] = {}
    if remote_manifest:
        for obj in remote_manifest.get("objects", []):
            if obj.get("key") and obj.get("sha256"):
                remote_sha[obj["key"]] = obj["sha256"]

    to_upload: list[dict] = []
    skipped: list[dict] = []
    for obj in manifest.get("objects", []):
        key = obj["key"]
        if key == "manifest.json" or obj.get("preserved"):
            continue
        local_path = bundle_dir / key
        if not local_path.is_file():
            continue
        if remote_manifest is not None and remote_sha.get(key) == obj.get("sha256"):
            skipped.append(obj)
        else:
            to_upload.append(obj)

    to_upload.sort(key=lambda o: (_upload_tier(o["key"]), o["key"]))
    if to_upload or remote_manifest is None:
        to_upload.append(_file_record(manifest_path, "manifest.json"))

    return {
        "to_upload": to_upload,
        "skipped": skipped,
        "upload_bytes": sum(o.get("bytes", 0) for o in to_upload),
        "skipped_bytes": sum(o.get("bytes", 0) for o in skipped),
        "remote_known": len(remote_sha),
    }


def upload_commands(
    bundle_dir: Path,
    bucket: str,
    tool: str = "wrangler",
    endpoint_url: str = "",
    *,
    remote_manifest: dict | None = None,
) -> list[list[str]]:
    """Build atomic R2 upload commands, skipping unchanged SHA-256 objects when diffing."""
    entries = diff_bundle(bundle_dir, remote_manifest)["to_upload"]
    cmds: list[list[str]] = []
    for obj in entries:
        key = obj["key"]
        local_file = str(bundle_dir / key)
        if tool == "wrangler":
            cmds.append([
                "wrangler", "r2", "object", "put",
                f"{bucket}/{key}",
                "--file", local_file,
                "--content-type", obj["content_type"],
                "--cache-control", obj["cache_control"],
                "--remote",
            ])
        elif tool == "aws":
            cmd = [
                "aws", "s3", "cp", local_file, f"s3://{bucket}/{key}",
                "--content-type", obj["content_type"],
                "--cache-control", obj["cache_control"],
            ]
            if endpoint_url:
                cmd.extend(["--endpoint-url", endpoint_url])
            cmds.append(cmd)
        else:
            raise ValueError(f"Unsupported upload tool: {tool}")
    return cmds


def check_commit(
    remote_manifest: dict | None,
    *,
    project: str = "",
    repo_slug: str = "",
    commit: str = "",
) -> dict:
    """Check whether a project/repo commit is already up to date in remote manifest."""
    if not remote_manifest:
        return {"status": "missing", "remote_commit": None, "requested_commit": commit or None}
    match = None
    for repo in remote_manifest.get("repos", []):
        if (project and repo.get("project") == project) or (repo_slug and repo.get("repo_slug") == repo_slug):
            match = repo
            break
    if not match:
        return {"status": "missing", "remote_commit": None, "requested_commit": commit or None}
    remote_commit = match.get("commit", "")
    if commit and remote_commit == commit:
        status = "up_to_date"
    else:
        status = "stale"
    return {"status": status, "remote_commit": remote_commit, "requested_commit": commit or None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Package, diff, and upload req-code-kb wiki/graph bundles to Cloudflare R2.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pk = sub.add_parser("pack", help="Pack site dist/wiki + dist/graph into a commit-addressed bundle")
    pk.add_argument("--site-dist", required=True, help="Output directory produced by site/sitegen.py")
    pk.add_argument("--out", required=True, help="Target bundle directory")
    pk.add_argument("--base-url", default="", help="Override base URL stored in manifest")
    pk.add_argument("--overlays-dir", default="", help="Directory holding <project>.json overlays")
    pk.add_argument("--project", action="append", default=[], help="Restrict pack to specific project name(s)")
    pk.add_argument("--merge-manifest", default="", help="Existing manifest.json path or URL to preserve untouched repos")
    pk.add_argument("--merge-wiki-manifest", default="", help="Existing wiki-manifest.json path or URL to preserve untouched repos")

    df = sub.add_parser("diff", help="Diff a local bundle against a remote manifest.json")
    df.add_argument("--bundle", required=True, help="Bundle directory created by 'pack'")
    df.add_argument("--remote-manifest", default="", help="Remote manifest.json path or URL")
    df.add_argument("--json", action="store_true", help="Print JSON diff report")

    up = sub.add_parser("upload", help="Upload a packed bundle to Cloudflare R2 in atomic tier order")
    up.add_argument("--bundle", required=True, help="Bundle directory created by 'pack'")
    up.add_argument("--bucket", required=True, help="R2 bucket name")
    up.add_argument("--tool", choices=("wrangler", "aws"), default="wrangler")
    up.add_argument("--endpoint-url", default="", help="S3 endpoint URL when using --tool aws")
    up.add_argument("--remote-manifest", default="", help="Remote manifest.json path or URL for incremental upload")
    up.add_argument("--dry-run", action="store_true", help="Print commands without uploading")

    cc = sub.add_parser("check-commit", help="Check whether a repo commit matches remote manifest.json")
    cc.add_argument("--remote-manifest", default="", help="Remote manifest.json path or URL")
    cc.add_argument("--project", default="", help="Project name")
    cc.add_argument("--repo-slug", default="", help="Repository owner/repo slug")
    cc.add_argument("--commit", required=True, help="Requested commit SHA")

    args = ap.parse_args(argv)
    if args.cmd == "pack":
        existing_m = load_json_source(args.merge_manifest) if args.merge_manifest else None
        existing_wm = load_json_source(args.merge_wiki_manifest) if args.merge_wiki_manifest else None
        info = pack_bundle(
            Path(args.site_dist),
            Path(args.out),
            args.base_url,
            overlays_dir=Path(args.overlays_dir) if args.overlays_dir else None,
            only_projects=set(args.project) if args.project else None,
            existing_manifest=existing_m,
            existing_wiki_manifest=existing_wm,
        )
        mb = info["totals"]["all_bytes"] / (1024 * 1024)
        print(f"打包完成：{info['count']} 个仓库，{len(info['objects'])} 个对象，约 {mb:.2f} MB -> {args.out}")
        return 0

    if args.cmd == "diff":
        remote_m = load_json_source(args.remote_manifest) if args.remote_manifest else None
        report = diff_bundle(Path(args.bundle), remote_m)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            up_mb = report["upload_bytes"] / (1024 * 1024)
            sk_mb = report["skipped_bytes"] / (1024 * 1024)
            print(
                f"增量对比：待上传 {len(report['to_upload'])} 个对象（{up_mb:.2f} MB），"
                f"跳过未变更 {len(report['skipped'])} 个对象（{sk_mb:.2f} MB）"
            )
        return 0

    if args.cmd == "check-commit":
        remote_m = load_json_source(args.remote_manifest) if args.remote_manifest else None
        result = check_commit(remote_m, project=args.project, repo_slug=args.repo_slug, commit=args.commit)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    remote_m = load_json_source(args.remote_manifest) if args.remote_manifest else None
    cmds = upload_commands(
        Path(args.bundle), args.bucket,
        tool=args.tool, endpoint_url=args.endpoint_url, remote_manifest=remote_m,
    )
    if args.dry_run:
        try:
            for cmd in cmds:
                print(shlex.join(cmd))
            print(f"# dry-run: 共 {len(cmds)} 条上传命令", file=sys.stderr)
        except BrokenPipeError:
            return 0
        return 0

    for cmd in cmds:
        subprocess.run(cmd, check=True)
    print(f"上传完成：共 {len(cmds)} 个对象 -> {args.bucket}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
