"""JSONL context manifest (issue #27): format, provenance, determinism.

The manifest is the machine-readable companion to a knowledge page:
meta record first, then one record per file in page order, each
stating why the file entered the context (seed / neighbor-1hop /
neighbor-2hop / doc). Same input must produce the same bytes; the
only field allowed to vary between builds is `generated_at`.

Run:  python3 tests/test_manifest.py
Uses a tiny synthetic repo (no network, no fixtures on disk).
"""

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from reqkb.parse import parse_repo
from reqkb.render import (
    manifest_shared_map,
    refresh_manifest_shared,
    render_manifest,
)
from reqkb.retrieve import build_context

REPO_FILES = {
    "core.py": '''"""Core module."""


def seed_fn():
    return 1
''',
    "caller.py": '''"""Caller module."""

from core import seed_fn


def run():
    return seed_fn()
''',
    "docs/guide.md": """# Guide

Installation history changelog license contributing roadmap community
support download archive release notes upgrade migration packaging
distribution platform compatibility requirements dependencies.

## Context Settings

`seed_fn` accepts `context_settings` to pass terminal color settings.
The context_settings parameter controls color output for the terminal.
""",
}

REQ_TEXT = """# test-manifest

给 `seed_fn` 加一个 `context_settings` 参数，让调用方能传终端 color 设置。
"""

# Filler modules dense in the requirement's words: they take the
# top-TFIDF seed slots so caller.py can only enter as a graph
# neighbour, which is the path under test.
for _i in range(6):
    REPO_FILES[f"filler{_i}.py"] = f'''"""context_settings color terminal settings for `seed_fn` {_i}."""


def configure_context_settings_{_i}(context_settings, color, terminal):
    """Apply context_settings: terminal color settings."""
    return context_settings, color, terminal
'''

GENERATED_AT = "2026-12-21T10:00:00+00:00"
SOURCE_SHA = "0" * 40


def build_ctx(repo_dir: str):
    files = parse_repo(repo_dir)
    return build_context(files, "test-manifest", REQ_TEXT)


def main() -> int:
    failures = []

    def check(cond, label):
        if not cond:
            failures.append(label)
            print(f"FAIL: {label}")

    with tempfile.TemporaryDirectory() as tmp:
        for name, text in REPO_FILES.items():
            path = os.path.join(tmp, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        ctx = build_ctx(tmp)
        index = {
            "test-manifest": {"files": ctx.file_paths(), "shared_with": []},
            "other-req": {"files": ["core.py"], "shared_with": []},
        }
        shared = manifest_shared_map(index, "test-manifest")
        manifest = render_manifest(ctx, SOURCE_SHA, shared, GENERATED_AT)

        lines = manifest.splitlines()
        records = [json.loads(line) for line in lines]
        meta, file_records = records[0], records[1:]

        check(list(meta) == ["type", "req_id", "generated_at",
                             "source_sha", "budget_tokens",
                             "total_tokens", "file_count", "tool",
                             "coverage", "uncovered", "uncovered_total"],
              "meta field order")
        check(meta["type"] == "meta" and meta["req_id"] == "test-manifest",
              "meta identity")
        check(meta["budget_tokens"] == 8000, "meta budget")
        check(meta["total_tokens"] == ctx.total_tokens, "meta total tokens")
        check(meta["file_count"] == len(ctx.files), "meta file count")
        check(meta["source_sha"] == SOURCE_SHA, "meta source sha")

        check([r["path"] for r in file_records] == ctx.file_paths(),
              "file order matches page order")
        check([r["tokens"] for r in file_records]
              == [f["tokens"] for f in ctx.files],
              "file tokens match context")
        by_path = {r["path"]: r for r in file_records}

        core = by_path.get("core.py", {})
        check(core.get("reason") == "seed" and core.get("hop") == 0,
              "defining file is a seed")
        check(core.get("shared_with") == ["other-req"],
              "shared_with lists the other requirement")

        caller = by_path.get("caller.py", {})
        check(caller.get("reason") == "neighbor-1hop"
              and caller.get("hop") == 1,
              "caller is a 1-hop neighbour")
        check("seed_fn" in caller.get("via", ""),
              "neighbour records the reaching symbol")
        check(caller.get("shared_with") == [], "unshared file lists []")

        guide = by_path.get("docs/guide.md", {})
        check(guide.get("reason") == "doc", "section hit is a doc")
        check(guide.get("anchor") == "Guide / Context Settings",
              "doc anchor is the section title path")
        check(guide.get("lines", "").startswith("L")
              and "-L" in guide.get("lines", ""),
              "doc lines carry the section range")

        # Determinism: same generated_at -> byte identical; a
        # different generated_at changes only the meta line.
        again = render_manifest(build_ctx(tmp), SOURCE_SHA, shared,
                                GENERATED_AT)
        check(again == manifest, "same input, same bytes")
        later = render_manifest(ctx, SOURCE_SHA, shared,
                                "2026-12-22T10:00:00+00:00")
        check(later.splitlines()[1:] == lines[1:],
              "generated_at is the only varying field")

        # Sibling refresh: a manifest written before other-req
        # existed gets its shared_with back-filled, meta untouched.
        kb_dir = os.path.join(tmp, "kb")
        req_dir = os.path.join(kb_dir, "requirements")
        os.makedirs(req_dir)
        stale = render_manifest(ctx, SOURCE_SHA, {}, GENERATED_AT)
        stale_path = os.path.join(req_dir, "test-manifest.jsonl")
        with open(stale_path, "w", encoding="utf-8") as fh:
            fh.write(stale)
        refresh_manifest_shared(kb_dir, index, "other-req")
        with open(stale_path, encoding="utf-8") as fh:
            refreshed = fh.read()
        check(refreshed.splitlines()[0] == stale.splitlines()[0],
              "refresh preserves the meta record verbatim")
        refreshed_by_path = {
            r["path"]: r
            for r in map(json.loads, refreshed.splitlines()[1:])
        }
        check(refreshed_by_path["core.py"]["shared_with"] == ["other-req"],
              "refresh back-fills shared_with")

    if failures:
        print(f"清单测试：{len(failures)} 项失败")
        return 1
    print("清单测试：全部通过（格式/入选原因/共享/确定性）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
