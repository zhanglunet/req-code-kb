#!/usr/bin/env python3
"""Package /wiki/ and /graph/ artifacts for Cloudflare R2 commit-addressed storage.

Stdlib only (Python 3.10+). Generates an upload-ready bundle directory and
dry-run / executable upload commands for ``wrangler`` or ``aws`` S3-compatible CLI.

Layout inside bundle directory:
    manifest.json
    repos/<owner>/<repo>/latest.json
    repos/<owner>/<repo>/<commit>/graph.json
    repos/<owner>/<repo>/<commit>/wiki.json
    repos/<owner>/<repo>/<commit>/index.html
    repos/<owner>/<repo>/<commit>/llms.txt

Usage:
    python3 tools/wiki_r2.py pack --site-dist /tmp/preview --out /tmp/r2-bundle
    python3 tools/wiki_r2.py upload --bundle /tmp/r2-bundle --bucket req-code-kb-wiki --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
MUTABLE_CACHE = "public, max-age=300"

CONTENT_TYPES = {
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_record(src: Path, dst: Path, rel_key: str) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return {
        "key": rel_key,
        "bytes": dst.stat().st_size,
        "sha256": _sha256(dst),
        "content_type": CONTENT_TYPES.get(dst.suffix.lower(), "application/octet-stream"),
        "cache_control": IMMUTABLE_CACHE if "/latest.json" not in rel_key and rel_key != "manifest.json" else MUTABLE_CACHE,
    }


def pack_bundle(site_dist: Path, out_dir: Path, base_url: str = "") -> dict:
    """Package built static wiki/graph assets into a commit-addressed R2 bundle."""
    wiki_manifest_path = site_dist / "wiki" / "manifest.json"
    if not wiki_manifest_path.is_file():
        raise FileNotFoundError(f"Missing {wiki_manifest_path}; run site/sitegen.py first.")

    wiki_manifest = json.loads(wiki_manifest_path.read_text(encoding="utf-8"))
    resolved_base = (base_url or wiki_manifest.get("base_url") or "https://req-code-kb.pages.dev").rstrip("/")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    totals = {"graph_bytes": 0, "wiki_html_bytes": 0, "wiki_json_bytes": 0, "llms_bytes": 0}
    objects: list[dict] = []
    repos_index: list[dict] = []

    for entry in wiki_manifest["projects"]:
        name = entry["project"]
        slug = entry["repo_slug"]
        commit = entry["commit"]
        prefix = f"repos/{slug}/{commit}"

        src_graph = site_dist / entry["graph_path"]
        src_html = site_dist / entry["wiki_path"]
        src_llms = site_dist / entry["llms_path"]
        src_overlay = ROOT / "site" / "wiki" / f"{name}.json"

        for label, p in (("graph", src_graph), ("html", src_html), ("llms", src_llms), ("overlay", src_overlay)):
            if not p.is_file():
                raise FileNotFoundError(f"Missing {label} artifact for {name}: {p}")

        r_graph = _copy_record(src_graph, out_dir / prefix / "graph.json", f"{prefix}/graph.json")
        r_wiki = _copy_record(src_overlay, out_dir / prefix / "wiki.json", f"{prefix}/wiki.json")
        r_html = _copy_record(src_html, out_dir / prefix / "index.html", f"{prefix}/index.html")
        r_llms = _copy_record(src_llms, out_dir / prefix / "llms.txt", f"{prefix}/llms.txt")

        totals["graph_bytes"] += r_graph["bytes"]
        totals["wiki_json_bytes"] += r_wiki["bytes"]
        totals["wiki_html_bytes"] += r_html["bytes"]
        totals["llms_bytes"] += r_llms["bytes"]
        objects.extend([r_graph, r_wiki, r_html, r_llms])

        latest_key = f"repos/{slug}/latest.json"
        latest_doc = {
            "project": name,
            "repo_slug": slug,
            "commit": commit,
            "date": entry["date"],
            "license": entry["license"],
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
        latest_path = out_dir / latest_key
        latest_path.write_text(json.dumps(latest_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        objects.append({
            "key": latest_key,
            "bytes": latest_path.stat().st_size,
            "sha256": _sha256(latest_path),
            "content_type": CONTENT_TYPES[".json"],
            "cache_control": MUTABLE_CACHE,
        })
        repos_index.append({
            "project": name,
            "repo_slug": slug,
            "commit": commit,
            "latest_key": latest_key,
            "wiki_key": r_html["key"],
        })

    bundle_manifest = {
        "generated": wiki_manifest["generated"],
        "base_url": resolved_base,
        "count": len(repos_index),
        "totals": {**totals, "all_bytes": sum(totals.values())},
        "repos": repos_index,
        "objects": objects,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(bundle_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bundle_manifest


def upload_commands(
    bundle_dir: Path,
    bucket: str,
    tool: str = "wrangler",
    endpoint_url: str = "",
) -> list[list[str]]:
    """Build deterministic R2 upload commands with immutable/mutable cache headers."""
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
    entries = list(manifest["objects"])
    manifest_file = bundle_dir / "manifest.json"
    entries.append({
        "key": "manifest.json",
        "content_type": CONTENT_TYPES[".json"],
        "cache_control": MUTABLE_CACHE,
    })

    cmds: list[list[str]] = []
    for obj in entries:
        key = obj["key"]
        local_file = str(manifest_file if key == "manifest.json" else bundle_dir / key)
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Package and upload req-code-kb wiki/graph bundles to Cloudflare R2.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pk = sub.add_parser("pack", help="Pack site dist/wiki + dist/graph into a commit-addressed bundle")
    pk.add_argument("--site-dist", required=True, help="Output directory produced by site/sitegen.py")
    pk.add_argument("--out", required=True, help="Target bundle directory")
    pk.add_argument("--base-url", default="", help="Override base URL stored in manifest")

    up = sub.add_parser("upload", help="Upload a packed bundle to Cloudflare R2")
    up.add_argument("--bundle", required=True, help="Bundle directory created by 'pack'")
    up.add_argument("--bucket", required=True, help="R2 bucket name")
    up.add_argument("--tool", choices=("wrangler", "aws"), default="wrangler")
    up.add_argument("--endpoint-url", default="", help="S3 endpoint URL when using --tool aws")
    up.add_argument("--dry-run", action="store_true", help="Print commands without uploading")

    args = ap.parse_args(argv)
    if args.cmd == "pack":
        info = pack_bundle(Path(args.site_dist), Path(args.out), args.base_url)
        mb = info["totals"]["all_bytes"] / (1024 * 1024)
        print(f"打包完成：{info['count']} 个仓库，{len(info['objects'])} 个对象，约 {mb:.2f} MB -> {args.out}")
        return 0

    cmds = upload_commands(Path(args.bundle), args.bucket, tool=args.tool, endpoint_url=args.endpoint_url)
    if args.dry_run:
        for cmd in cmds:
            print(shlex.join(cmd))
        print(f"# dry-run: 共 {len(cmds)} 条上传命令", file=sys.stderr)
        return 0

    for cmd in cmds:
        subprocess.run(cmd, check=True)
    print(f"上传完成：共 {len(cmds)} 个对象 -> {args.bucket}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
