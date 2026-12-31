"""Tests for tools/wiki_gen.py and tools/wiki_r2.py."""

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "site"), str(ROOT / "tools")]

import knowledge  # noqa: E402
import sitegen  # noqa: E402
import wiki  # noqa: E402
import wiki_gen  # noqa: E402
import wiki_r2  # noqa: E402


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class WikiGenAndR2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.projects = {p["name"]: p for p in knowledge.load()}
        cls.about = json.loads((knowledge.DATA / "about.json").read_text(encoding="utf-8"))

    def test_draft_overlay_and_invariants(self):
        for name in ("linkding", "umami", "full-stack-fastapi-template", "Django-CRM", "unleash"):
            with self.subTest(project=name):
                graph = self.projects[name]
                ov = wiki_gen.build_draft_overlay(graph, self.about.get(name))
                self.assertEqual(ov["project"], name)
                self.assertEqual(ov["source"], "draft")
                verif = wiki.verify_overlay(graph, ov)
                self.assertEqual(verif["passed"], verif["total"])
                self.assertGreater(verif["total"], 0)
                wiki_gen._validate_handler_invariant(graph, ov)
                # Ensure no overlapping architecture layer prefixes
                dirs = [d for layer in ov["architecture"]["layers"] for d in layer["dirs"]]
                for i in range(len(dirs)):
                    for j in range(i + 1, len(dirs)):
                        self.assertFalse(wiki_gen._is_overlapping(dirs[i], dirs[j]), (name, dirs[i], dirs[j]))

    def test_evidence_pack_and_cost_estimate(self):
        graph = self.projects["linkding"]
        ov = wiki_gen.build_draft_overlay(graph, self.about.get("linkding"))
        idx = wiki.GraphIndex(graph)
        pack = wiki_gen.build_evidence_pack(idx, ov)
        self.assertEqual(pack["project"], "linkding")
        self.assertIn("chains", pack)
        cost = wiki_gen.estimate_cost(pack)
        self.assertGreaterEqual(cost["economy_usd"], 0.03)
        self.assertLessEqual(cost["economy_usd"], 0.12)
        self.assertGreaterEqual(cost["flagship_usd"], 0.30)
        self.assertLessEqual(cost["flagship_usd"], 0.80)

    def test_llm_polish_happy_retry_and_fallback(self):
        graph = self.projects["linkding"]
        draft = wiki_gen.build_draft_overlay(graph, self.about.get("linkding"))

        good = json.loads(json.dumps(draft))
        good["tagline"] = "润色后的书签收藏系统"
        bad = json.loads(json.dumps(draft))
        bad["domains"][0]["tables"].append("no_such_table")

        # 1. Happy path
        with mock.patch.object(
            wiki_gen.urllib.request, "urlopen",
            return_value=_FakeResp({"choices": [{"message": {"content": json.dumps(good, ensure_ascii=False)}}]}),
        ):
            out = wiki_gen.polish_with_llm(
                graph, draft, base_url="https://example.com/v1", model="m", api_key="k"
            )
        self.assertEqual(out["source"], "llm")
        self.assertEqual(out["tagline"], "润色后的书签收藏系统")

        # 2. Retry after bad citation succeeds on attempt 2
        seq = [
            _FakeResp({"choices": [{"message": {"content": json.dumps(bad, ensure_ascii=False)}}]}),
            _FakeResp({"choices": [{"message": {"content": json.dumps(good, ensure_ascii=False)}}]}),
        ]
        with mock.patch.object(wiki_gen.urllib.request, "urlopen", side_effect=seq) as mocked:
            out = wiki_gen.polish_with_llm(
                graph, draft, base_url="https://example.com/v1", model="m", api_key="k"
            )
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(out["source"], "llm")

        # 3. Persistent bad citation falls back to draft when requested
        with mock.patch.object(
            wiki_gen.urllib.request, "urlopen",
            side_effect=[
                _FakeResp({"choices": [{"message": {"content": json.dumps(bad, ensure_ascii=False)}}]}),
                _FakeResp({"choices": [{"message": {"content": json.dumps(bad, ensure_ascii=False)}}]}),
            ],
        ):
            out = wiki_gen.polish_with_llm(
                graph, draft, base_url="https://example.com/v1", model="m", api_key="k",
                fallback_draft=True,
            )
        self.assertEqual(out["source"], "draft")

    def test_r2_pack_and_upload_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            bundle = Path(tmp) / "bundle"
            sitegen.build_site(ROOT / "site" / "sources.json", dist, "https://example.com")
            info = wiki_r2.pack_bundle(dist, bundle, "https://example.com")
            self.assertEqual(info["count"], len(wiki.load_overlays()))
            manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["count"], info["count"])
            self.assertTrue((bundle / "wiki-manifest.json").is_file())
            wiki_manifest = json.loads((bundle / "wiki-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(wiki_manifest["count"], info["count"])
            for obj in manifest["objects"]:
                p = bundle / obj["key"]
                self.assertTrue(p.is_file(), obj["key"])
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), obj["sha256"])
                if wiki_r2.is_mutable_key(obj["key"]):
                    self.assertEqual(obj["cache_control"], wiki_r2.MUTABLE_CACHE)
                else:
                    self.assertEqual(obj["cache_control"], wiki_r2.IMMUTABLE_CACHE)

            # Spot-check latest.json & O(1) projects/<name>.json structure
            first_repo = manifest["repos"][0]
            latest = json.loads((bundle / first_repo["latest_key"]).read_text(encoding="utf-8"))
            proj_ptr = json.loads((bundle / first_repo["project_key"]).read_text(encoding="utf-8"))
            self.assertEqual(latest, proj_ptr)
            self.assertEqual(latest["commit"], first_repo["commit"])
            self.assertIn("wiki_html", latest["artifacts"])

            # Verify atomic upload tier ordering
            diff_all = wiki_r2.diff_bundle(bundle, None)
            keys = [o["key"] for o in diff_all["to_upload"]]
            self.assertEqual(keys[-1], "manifest.json")
            self.assertEqual(keys[-2], "wiki-manifest.json")
            first_ptr = next(i for i, k in enumerate(keys) if k.startswith("projects/") or k.endswith("/latest.json"))
            last_imm = max(i for i, k in enumerate(keys) if not wiki_r2.is_mutable_key(k))
            self.assertLess(last_imm, first_ptr)

            wrangler_cmds = wiki_r2.upload_commands(bundle, "my-bucket", tool="wrangler")
            self.assertEqual(len(wrangler_cmds), len(manifest["objects"]) + 1)
            self.assertEqual(wrangler_cmds[0][:4], ["wrangler", "r2", "object", "put"])
            self.assertIn("--cache-control", wrangler_cmds[-1])
            self.assertIn(wiki_r2.MUTABLE_CACHE, wrangler_cmds[-1])

            aws_cmds = wiki_r2.upload_commands(
                bundle, "my-bucket", tool="aws", endpoint_url="https://acct.r2.cloudflarestorage.com"
            )
            self.assertEqual(aws_cmds[0][:3], ["aws", "s3", "cp"])
            self.assertIn("--endpoint-url", aws_cmds[0])

    def test_r2_diff_merge_and_check_commit(self):
        import wiki_batch

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            b1 = tdir / "b1"
            b2 = tdir / "b2"
            merged = tdir / "merged"
            self.assertEqual(
                wiki_batch.main([
                    "build", "--source", "site", "--project", "linkding",
                    "--reuse-site-graph", "--work-dir", str(b1),
                ]),
                0,
            )
            self.assertEqual(
                wiki_batch.main([
                    "build", "--source", "site", "--project", "umami",
                    "--reuse-site-graph", "--work-dir", str(b2),
                ]),
                0,
            )
            m1 = json.loads((b1 / "bundle" / "manifest.json").read_text(encoding="utf-8"))
            wm1 = json.loads((b1 / "bundle" / "wiki-manifest.json").read_text(encoding="utf-8"))

            # Identical remote manifest => 0 objects to upload
            diff_same = wiki_r2.diff_bundle(b1 / "bundle", m1)
            self.assertEqual(diff_same["to_upload"], [])
            self.assertEqual(len(diff_same["skipped"]), len(m1["objects"]))

            # check_commit statuses
            ld = m1["repos"][0]
            self.assertEqual(
                wiki_r2.check_commit(m1, project="linkding", commit=ld["commit"])["status"],
                "up_to_date",
            )
            self.assertEqual(
                wiki_r2.check_commit(m1, project="linkding", commit="0000000")["status"],
                "stale",
            )
            self.assertEqual(
                wiki_r2.check_commit(m1, project="umami", commit="abc")["status"],
                "missing",
            )

            # Merging b2 onto existing remote m1 preserves linkding metadata and uploads only umami + global manifests
            info = wiki_r2.merge_bundles(
                [b2 / "bundle"], merged, existing_manifest=m1, existing_wiki_manifest=wm1
            )
            self.assertEqual(info["count"], 2)
            diff_inc = wiki_r2.diff_bundle(merged, m1)
            upload_keys = [o["key"] for o in diff_inc["to_upload"]]
            self.assertTrue(any("umami" in k for k in upload_keys))
            self.assertFalse(any("linkding" in k for k in upload_keys))
            self.assertEqual(upload_keys[-2:], ["wiki-manifest.json", "manifest.json"])

            # Mutating one file in b1 causes only that file + manifest to upload
            mutated = tdir / "mutated"
            wiki_r2.merge_bundles([b1 / "bundle"], mutated)
            llms_obj = next(o for o in m1["objects"] if o["key"].endswith("/llms.txt"))
            target_llms = mutated / llms_obj["key"]
            target_llms.write_text(target_llms.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
            mut_m = json.loads((mutated / "manifest.json").read_text(encoding="utf-8"))
            llms_entry = next(o for o in mut_m["objects"] if o["key"] == llms_obj["key"])
            llms_entry["sha256"] = hashlib.sha256(target_llms.read_bytes()).hexdigest()
            (mutated / "manifest.json").write_text(json.dumps(mut_m), encoding="utf-8")
            diff_mut = wiki_r2.diff_bundle(mutated, m1)
            self.assertEqual([o["key"] for o in diff_mut["to_upload"]], [llms_obj["key"], "manifest.json"])

    def test_wiki_batch_end_to_end(self):
        import wiki_batch

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            gh_out = tdir / "gh.out"
            self.assertEqual(
                wiki_batch.main([
                    "plan", "--source", "site", "--projects", "linkding,umami",
                    "--limit", "1", "--github-output", str(gh_out),
                ]),
                0,
            )
            out_text = gh_out.read_text(encoding="utf-8")
            self.assertIn("has_work=true", out_text)
            matrix_line = next(ln for ln in out_text.splitlines() if ln.startswith("matrix="))
            self.assertEqual(len(json.loads(matrix_line.split("=", 1)[1])), 1)

            w1 = tdir / "work" / "w1"
            self.assertEqual(
                wiki_batch.main([
                    "build", "--source", "site", "--project", "linkding",
                    "--reuse-site-graph", "--work-dir", str(w1),
                ]),
                0,
            )
            summary = tdir / "summary.md"
            self.assertEqual(
                wiki_batch.main([
                    "merge-publish", "--bundles-dir", str(tdir / "work"),
                    "--out", str(tdir / "merged"),
                    "--bucket", "test-bucket",
                    "--dry-run", "--summary-file", str(summary),
                ]),
                0,
            )
            self.assertIn("linkding", summary.read_text(encoding="utf-8"))
            self.assertTrue((tdir / "merged" / "manifest.json").is_file())
            self.assertTrue((tdir / "merged" / "wiki-manifest.json").is_file())

    def test_wiki_batch_follows_upstream(self):
        import wiki_batch

        pinned = {r["name"]: r["commit"] for r in wiki_batch.load_catalog("site")}
        new = "1" * 40

        def head(url):
            if url.endswith("/umami"):
                raise RuntimeError("gone")
            return new if url.endswith("/linkding") else pinned["healthchecks"]

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            remote = tdir / "manifest.json"
            remote.write_text(json.dumps({"repos": [
                {"project": n, "commit": pinned[n]} for n in ("healthchecks", "linkding", "umami")]}), encoding="utf-8")
            plan = ["plan", "--source", "site", "--remote-manifest", str(remote), "--resolve-head", "--projects"]
            with mock.patch.object(wiki_batch, "_resolve_head_commit", head), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out, mock.patch("sys.stderr", io.StringIO()):
                wiki_batch.main([*plan, "healthchecks,linkding,umami"])
                found = json.loads(out.getvalue())
                # When nothing can be reached, the run must not look like a quiet week.
                with self.assertRaises(SystemExit):
                    wiki_batch.main([*plan, "umami"])
            self.assertEqual([(m["project"], m["commit"]) for m in found["matrix"]], [("linkding", new)])
            self.assertEqual((found["skipped_up_to_date"], found["unresolved"]), (1, ["umami"]))

            # The build takes the planned commit, not the pinned one.
            graph = {**self.projects["linkding"], "commit": new}
            with mock.patch.object(wiki_batch.site_graph, "export", return_value=[]) as export, \
                    mock.patch.object(wiki_batch.site_graph, "pack", return_value=graph), \
                    mock.patch.object(wiki_batch.site_graph, "license_of", return_value=["MIT", "LICENSE"]), \
                    mock.patch.object(wiki_batch.site_graph, "libraries", return_value={}):
                wiki_batch.main(["build", "--source", "site", "--project", "linkding", "--commit", new,
                                 "--reuse-site-graph", "--work-dir", str(tdir / "w")])
            self.assertEqual(export.call_args[0][0]["commit"], new)
            built = json.loads((tdir / "w" / "bundle" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(built["repos"][0]["commit"], new)
            with self.assertRaises(SystemExit):
                wiki_batch.main(["build", "--project", "linkding", "--project", "umami", "--commit", new,
                                 "--work-dir", str(tdir / "w2")])

    def test_curated_overlay_on_a_newer_commit(self):
        import wiki_batch

        graph = json.loads(json.dumps(self.projects["mealie"]))
        curated = json.loads((wiki.WIKI_DIR / "mealie.json").read_text(encoding="utf-8"))
        self.assertEqual(wiki.prune_overlay(graph, curated), (curated, []))

        # Upstream renamed a file, and an entry of a featured chain is gone.
        file = curated["architecture"]["layers"][0]["key_files"][0]
        entry = curated["featured_chains"][0]["entry_id"]
        for row in graph["file"]:
            if row[0] == file:
                row[0] = file + ".renamed"
        for row in graph["entry"]:
            if row[7] == entry:
                row[7] = entry + "-new"
        with self.assertRaises(ValueError):
            wiki.verify_overlay(graph, curated)
        pruned, gone = wiki.prune_overlay(graph, curated)
        wiki.verify_overlay(graph, pruned)
        self.assertIn(file, gone)
        self.assertEqual(len(pruned["featured_chains"]), len(curated["featured_chains"]) - 1)
        self.assertEqual(len(pruned["architecture"]["layers"]), len(curated["architecture"]["layers"]))
        self.assertEqual(pruned["overview"], curated["overview"])

        args = mock.Mock(overwrite_curated=False)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            # At the pinned commit a wrong citation is still an error.
            with self.assertRaises(ValueError):
                wiki_batch._build_overlay_for_repo({"name": "mealie"}, graph, {}, args)
            graph["commit"] = "1" * 40
            self.assertEqual(wiki_batch._build_overlay_for_repo({"name": "mealie"}, graph, {}, args), pruned)
        self.assertIn(file, err.getvalue())

    def test_the_weekly_sync_keeps_what_an_ai_wrote(self):
        import wiki_batch

        graph = json.loads(json.dumps(self.projects["mealie"]))
        written = json.loads((wiki.WIKI_DIR / "mealie.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(wiki, "WIKI_DIR", Path(tmp)):
            for source, kept in (("llm", True), ("draft", False)):
                overlay = {**written, "source": source}
                (Path(tmp) / "mealie.json").write_text(json.dumps(overlay), encoding="utf-8")
                for commit in (graph["commit"], "1" * 40):
                    with self.subTest(source=source, commit=commit[:7]):
                        built = wiki_batch._build_overlay_for_repo(
                            {"name": "mealie"}, {**graph, "commit": commit}, {},
                            mock.Mock(overwrite_curated=False, mode="draft"))
                        self.assertEqual(built == overlay, kept)

    def test_r2_edge_mjs(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        proc = subprocess.run(
            [node, "--test", str(ROOT / "tests" / "test_r2_edge.mjs")],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)


if __name__ == "__main__":
    unittest.main()
