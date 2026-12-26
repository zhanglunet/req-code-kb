"""The usage docs on the site: every link inside it leads somewhere."""

import html
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, os.path.join(ROOT, "site"))

import sitegen


class Site(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.out = Path(tmp.name) / "dist"
        sitegen.build_site(ROOT / "site" / "sources.json", cls.out, "https://example.com")

    def test_links_and_images_of_the_docs(self):
        pages = [self.out / "index.html", *sorted((self.out / "docs").glob("*.html"))]
        self.assertEqual(len(pages), len(sitegen.DOCS) + 2)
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
            for path in re.findall(re.escape(sitegen.REPO_URL) + r'/blob/main/([^"#]+)', text):
                with self.subTest(page=name, path=path):
                    self.assertTrue((ROOT / path).is_file())

    def test_the_prompt_for_ai_tools(self):
        self.assertIn(f"{sitegen.RAW_URL}/docs/for-ai.md ", sitegen.ai_prompt())
        # The README and the home page show the same text as the guide.
        self.assertIn(sitegen.ai_prompt(), (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn(html.escape(sitegen.ai_prompt()),
                      (self.out / "index.html").read_text(encoding="utf-8"))
        self.assertIn("docs/for-ai.md", (self.out / "llms.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
