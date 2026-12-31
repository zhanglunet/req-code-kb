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
            for obj in manifest["objects"]:
                p = bundle / obj["key"]
                self.assertTrue(p.is_file(), obj["key"])
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), obj["sha256"])
                if obj["key"].endswith("/latest.json"):
                    self.assertEqual(obj["cache_control"], wiki_r2.MUTABLE_CACHE)
                else:
                    self.assertEqual(obj["cache_control"], wiki_r2.IMMUTABLE_CACHE)

            # Spot-check latest.json structure
            first_repo = manifest["repos"][0]
            latest = json.loads((bundle / first_repo["latest_key"]).read_text(encoding="utf-8"))
            self.assertEqual(latest["commit"], first_repo["commit"])
            self.assertIn("wiki_html", latest["artifacts"])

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


if __name__ == "__main__":
    unittest.main()
