"""The usage docs on the site: every link inside it leads somewhere."""

import html
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, os.path.join(ROOT, "site"))

import evaluation
import sitegen


class Site(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.out = Path(tmp.name) / "dist"
        sitegen.build_site(ROOT / "site" / "sources.json", cls.out, "https://example.com")

    def test_links_and_images_of_the_docs(self):
        pages = [self.out / "index.html", *sorted((self.out / "demo").rglob("index.html")),
                 self.out / "evaluation" / "index.html", *sorted((self.out / "docs").glob("*.html"))]
        self.assertEqual(len(pages), len(sitegen.DOCS) + 6)
        for page in pages:
            text = page.read_text(encoding="utf-8")
            for link in re.findall(r'(?:href|src)="([^"]+)"', text):
                path, _, anchor = unquote(html.unescape(link)).partition("#")
                if "://" in path:
                    continue
                target = (page.parent / path).resolve() if path else page
                with self.subTest(page=page.name, link=link):
                    self.assertTrue(target.is_file())
                    if anchor:
                        self.assertIn(f'id="{anchor}"', target.read_text(encoding="utf-8"))

    def test_links_to_other_files_go_to_github(self):
        for name, _ in sitegen.DOCS:
            text = (self.out / "docs" / f"{name}.html").read_text(encoding="utf-8")
            for path in re.findall(re.escape(sitegen.REPO_URL) + r'/(?:blob|tree)/main/([^"#]+)', text):
                with self.subTest(page=name, path=path):
                    self.assertTrue((ROOT / path).exists())

    def test_the_prompt_for_ai_tools(self):
        self.assertIn(f"{sitegen.RAW_URL}/docs/for-ai.md ", sitegen.ai_prompt())
        # The README and the home page show the same text as the guide.
        self.assertIn(sitegen.ai_prompt(), (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn(html.escape(sitegen.ai_prompt()),
                      (self.out / "index.html").read_text(encoding="utf-8"))
        self.assertIn("docs/for-ai.md", (self.out / "llms.txt").read_text(encoding="utf-8"))

    def test_the_demo(self):
        stored = ROOT / "site" / "demo"
        for i, project in enumerate(json.loads((stored / "projects.json").read_text(encoding="utf-8"))):
            page = (self.out / "demo" / (project["id"] if i else "") / "index.html").read_text(encoding="utf-8")
            data = json.loads(re.search(r'id="demo-data">(.*?)</script>', page, re.S)[1])
            self.assertEqual(data, json.loads(
                (stored / project["id"] / "answers.json").read_text(encoding="utf-8")))
            self.assertEqual(data["commit"], project["commit"])
            asked = {(command, item[command]["what"]) for item in data["items"]
                     for command in ("impact", "chain") if command in item}
            steps = re.findall(r'data-ask="reqkb (\w+) ([^"]+)"', page)
            self.assertEqual(len(steps), 4)
            for command, what in steps:
                with self.subTest(project=project["id"], command=command, what=what):
                    self.assertIn((command, html.unescape(what).strip('"')), asked)

    def test_the_scores(self):
        page = (self.out / "evaluation" / "index.html").read_text(encoding="utf-8")
        results = json.loads((ROOT / "tools" / "selfeval" / "results.json").read_text(encoding="utf-8"))
        for name, found in results.items():
            with self.subTest(project=name):
                self.assertIn(f">{name}</a>", page)
                if "tables" in found:
                    self.assertIn(f'title="{found["tables"]["sure"]} / {found["tables"]["real"]}"', page)

    def test_scores_of_no_round_yet(self):
        rounds = [one for one in evaluation.load()[2] if one["name"] != "最新"]
        changed = json.loads(json.dumps(rounds[-1]["scores"]))
        changed["linkding"]["tables"]["sure"] += 1
        with mock.patch.object(evaluation, "scores", return_value=changed):
            names = [one["name"] for one in evaluation.load()[2]]
        self.assertEqual(names, [*(one["name"] for one in rounds), "最新"])

    def test_code_inside_a_link(self):
        self.assertEqual(sitegen.inline("[`a_b`](c.md) **`*d*`**"),
                         '<a href="c.md"><code>a_b</code></a> <strong><code>*d*</code></strong>')

    def test_install_commands_match_the_docs(self):
        home = html.unescape((self.out / "index.html").read_text(encoding="utf-8"))
        docs = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "docs").glob("*.md"))
        commands = re.findall(r"^(?:.*<code>)?(pipx install .*?|npx skills add .*?|/plugin .*?)(?:</code>.*)?$", home, re.M)
        self.assertGreaterEqual(len(commands), 5)
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(command.replace("[languages,mcp]", "[mcp]"), docs)


if __name__ == "__main__":
    unittest.main()
