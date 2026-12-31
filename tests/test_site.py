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
sys.path[:0] = [os.path.join(ROOT, "site"), os.path.join(ROOT, "tools")]

import evaluation
import developers
import home
import menu
import object_map
import site_graph
import sitegen
import wiki


class Site(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.out = Path(tmp.name) / "dist"
        sitegen.build_site(ROOT / "site" / "sources.json", cls.out, "https://example.com")

    def test_links_and_images_of_the_docs(self):
        pages = [self.out / "index.html", *(self.out / page[0] / "index.html" for page in home.GUIDE), self.out / "developers" / "index.html", *sorted((self.out / "demo").rglob("index.html")),
                 self.out / "evaluation" / "index.html", self.out / "graph" / "index.html",
                 *sorted((self.out / "docs").glob("*.html"))]
        self.assertEqual(len(pages), len(sitegen.DOCS) + 8 + len(home.GUIDE))
        for page in pages:
            text = page.read_text(encoding="utf-8")
            for link in re.findall(r'(?:href|src)="([^"]+)"', text):
                path, _, anchor = unquote(html.unescape(link)).partition("#")
                if "://" in path or anchor.startswith("/"):  # a place in the graph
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
        # The README and the page for developers show the same text as the guide.
        self.assertIn(sitegen.ai_prompt(), (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn(html.escape(sitegen.ai_prompt()),
                      (self.out / "developers" / "index.html").read_text(encoding="utf-8"))
        self.assertIn("docs/for-ai.md", (self.out / "llms.txt").read_text(encoding="utf-8"))

    def test_the_graph(self):
        """Relations lead to things that are there, and there is no source."""
        index = json.loads((self.out / "graph" / "index.json").read_text(encoding="utf-8"))
        wanted = [p["name"] for p in site_graph.projects()]
        self.assertEqual([p["name"] for p in index["projects"]], wanted)
        page = (self.out / "graph" / "index.html").read_text(encoding="utf-8")
        for name in wanted:
            with self.subTest(project=name):
                self.assertIn(f'href="#/{name}"', page)
                data = json.loads((self.out / "graph" / f"{name}.json").read_text(encoding="utf-8"))
                things = sum(len(data[kind]) for kind in site_graph.KINDS)
                files = len(data["file"])
                for edges in data["edges"].values():
                    for start, end, _, way, *places in edges:
                        self.assertTrue(start < things and end < things and way < len(data["ways"]))
                        for place in places[0] if places else ():
                            self.assertLess(place[0] if isinstance(place, list) else 0, files)
                self.assertTrue(data["entry"] and data["license"][0])
        self.assertEqual(page.count('id="kg-view"'), 1)
        for project in index["projects"]:  # what it is for, in Chinese
            self.assertTrue(all(project["about"]), project["name"])
            self.assertIn(project["about"][0], page)
        self.assertLess(page.index("layer-map.js"), page.index("graph.js"))

    def test_business_names_in_the_graph(self):
        """Each table of these projects has one name, and none is left over."""
        found = {path.stem: json.loads(path.read_text(encoding="utf-8"))
                 for path in (ROOT / "site" / "graph" / "names").glob("*.json")}
        self.assertLessEqual({"healthchecks", "linkding", "mealie"}, set(found))
        index = json.loads((self.out / "graph" / "index.json").read_text(encoding="utf-8"))
        for name, names in found.items():
            with self.subTest(project=name):
                data = json.loads((self.out / "graph" / f"{name}.json").read_text(encoding="utf-8"))
                self.assertEqual(data["names"], names)
                self.assertEqual(set(names), {t[0] for t in data["table"] if t[0] != "<dynamic>"})
                self.assertTrue(all(len(n) == 2 and all(n) for n in names.values()))
                self.assertEqual(len({n[0] for n in names.values()}), len(names))
        self.assertIn("监控任务", [t[4] for t in index["table"] if len(t) > 4])

    def test_facts_in_the_smaller_form(self):
        at = {"at": ["app.py:3"], "basis": "certain"}
        rows = [
            {"type": "header", "commit": "c", "commit_date": "2027-01-01", "languages": ["python"], "counts": {}},
            {"type": "file", "id": "file:app.py", "kind": "code", "analysed": True, "about": "secret", **at},
            {"type": "entry", "id": "endpoint:GET /", "kind": "http", "name": "/", "framework": "Flask", "method": "GET", **at},
            {"type": "code", "id": "implementation:app.py::f@2", "name": "f", "path": "app.py", "end": 9, **at},
            {"type": "table", "id": "table:post", "name": "post", "model": None, "named_by_rule": False, **at},
            {"type": "runs", "from": "endpoint:GET /", "to": "implementation:app.py::f@2", "way": "handler", **at},
            {"type": "reads", "from": "endpoint:GET /", "to": "table:post", **at},
            {"type": "reads", "from": "implementation:app.py::f@2", "to": "table:post",
             "at": ["app.py:5", "gone.py:1"], "basis": "possible"},
            {"type": "unknown", "reason": "call", "from": "implementation:app.py::f@2", "detail": "secret()", **at}]
        data = site_graph.pack({"name": "x", "url": "https://example.com/x.git"}, rows)
        self.assertEqual(data["code"], [["f", 0, 3, 9, 2]])
        self.assertEqual(data["edges"]["runs"], [[3, 1, 1, 1, [3]]])
        self.assertEqual(data["ways"], ["", "handler"])
        # The functions on the way tell the lines, not the entry.
        self.assertEqual(data["edges"]["reads"], [[1, 2, 0, 0, [5, [-1, 1]]], [3, 2, 1, 0]])
        self.assertEqual(data["unknown"], [["call", 1, 0, 3]])
        self.assertNotIn("secret", json.dumps(data))

    def test_what_a_project_is_built_with(self):
        self.assertEqual(site_graph.declared("requirements.txt", "# x\n-r y.txt\nDjango_Foo[a]>=2 ; python_version>'3'\n"),
                         [("PyPI", "django-foo", ">=2")])
        self.assertEqual(site_graph.declared("package.json", '{"dependencies": {"a": "^1", "own": "workspace:*"},'
                                             ' "devDependencies": {"b": "1"}}'), [("npm", "a", "^1")])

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

    def test_the_example_on_the_home_page(self):
        items = json.loads((ROOT / "site" / "demo" / "microblog" / "answers.json")
                           .read_text(encoding="utf-8"))["items"]
        answer = next(item for item in items if item["name"] == "CHAPTER 8")["impact"]["text"]
        for names, _, _ in home.EXAMPLE:
            for name in names:
                with self.subTest(name=name):
                    self.assertIn(f"\n  {name}（", answer)

    def test_the_tables_with_business_names(self):
        items = json.loads((ROOT / "site" / "demo" / "microblog" / "answers.json")
                           .read_text(encoding="utf-8"))["items"]
        answers = {item["name"]: item["impact"]["text"] for item in items if item["kind"] == "table"}
        for table, count, _, _ in home.OBJECTS:
            with self.subTest(table=table):
                self.assertIn(f"读写它的接口：{count} 个\n", answers[table])
        self.assertIn("改过读写它的代码或模型的需求：6 条\n", answers["post"])
        routes = developers.ONTOLOGY_OUTPUT.partition("读写它的接口")[2].splitlines()
        for line in [f"读写它的接口{routes[0]}", routes[1]]:
            self.assertIn(line + "\n", answers["post"])

    def test_the_map_of_objects(self):
        data = object_map.load()  # fails when a page or requirement has no plain words
        self.assertCountEqual([one["table"] for one in data["objects"]],
                              [table for table, _, _, keep in home.OBJECTS if keep == "留下"])
        labels = {table: label for table, _, label, _ in home.OBJECTS}
        for one in data["objects"]:
            with self.subTest(table=one["table"]):
                self.assertEqual(one["label"], labels[one["table"]])
        post = [page["label"] for page in data["pages"] if "post" in page["tables"]]
        self.assertEqual(post, ["首页", "发现", "搜索", "个人主页", "给手机应用的用户资料"])
        self.assertEqual(sum("post" in one["tables"] for one in data["requirements"]), 6)
        page = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="object-map"', page)
        self.assertTrue((self.out / "assets" / "object-map.js").exists())

    def test_the_logo(self):
        for url in ("index.html", "developers/index.html", "graph/index.html", "demo/index.html"):
            with self.subTest(url=url):
                page = (self.out / url).read_text(encoding="utf-8")
                self.assertIn('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" class="brand-mark"', page)
                icon = re.search(r'rel="icon" href="([^"]+)"', page)[1]
                self.assertTrue((self.out / url).parent.joinpath(icon).resolve().exists())
        for name in ("icon-180.png", "social.png"):
            self.assertTrue((self.out / "assets" / name).exists())

    def test_no_commands_on_the_home_page(self):
        for url in ("", *(page[0] for page in home.GUIDE)):
            with self.subTest(url=url):
                page = (self.out / url / "index.html").read_text(encoding="utf-8")
                if not url:  # the one command people may want at once
                    self.assertEqual(page.count(home.INSTALL), 1)
                    page = page.replace(home.INSTALL, "")
                self.assertNotRegex(page, r"pipx|npx|reqkb (?:impact|chain|trace|ontology)|--\w+ ")

    def test_links_to_the_homepage_given_out_before(self):
        """Every section it had is still on it, or on the page it leads to."""
        page = (self.out / "index.html").read_text(encoding="utf-8")
        moved = json.loads(re.search(r"var moved=(\{.*?\});", page)[1])
        for id_ in ("map", "use", "what", "example", "names", "when", "prepare", "steps", "ask", "limits", "words",
                    "faq", "next"):
            with self.subTest(section=id_):
                target = self.out / moved.get(id_, "") / "index.html"
                self.assertIn(f'id="{id_}"', target.read_text(encoding="utf-8"))

    def test_the_text_for_agents(self):
        """What it says to read is on the site, complete, with links that work from anywhere."""
        page = html.unescape((self.out / "index.html").read_text(encoding="utf-8"))
        self.assertIn(f"<code>{home.AGENT_ASK}</code>", page)
        self.assertIn(home.AGENT_ASK, (ROOT / "README.md").read_text(encoding="utf-8"))
        path = re.search(r"https://req-code-kb\.pages\.dev/(\S+) ", home.AGENT_ASK)[1]
        guide = (self.out / path).read_text(encoding="utf-8")
        self.assertIn("reqkb install", guide)
        self.assertNotRegex(guide, r"\]\((?!https:)")

    def test_every_page_has_the_menu(self):
        for page in self.out.rglob("index.html"):
            text = page.read_text(encoding="utf-8")
            with self.subTest(page=str(page.relative_to(self.out))):
                self.assertNotIn("{{", re.sub(r"<script.*?</script>", "", text, flags=re.S))
                for _, _, pages in menu.MENU:
                    for name, _, _ in pages:
                        self.assertIn(f">{name}</a>", text)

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
        home = html.unescape((self.out / "developers" / "index.html").read_text(encoding="utf-8"))
        docs = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "docs").glob("*.md"))
        commands = re.findall(r"^(?:.*<code>)?(pipx install .*?|npx reqkb install.*?|/plugin .*?)(?:</code>.*)?$", home, re.M)
        self.assertGreaterEqual(len(commands), 5)
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(command.replace("[languages,mcp]", "[mcp]"), docs)


    def test_the_wiki(self):
        overlays = wiki.load_overlays()
        self.assertGreaterEqual(len(overlays), 2)
        projects = {p["name"]: p for p in wiki.knowledge.load()}
        self.assertEqual(len(overlays), len(projects))
        portal = self.out / "wiki" / "index.html"
        manifest_path = self.out / "wiki" / "manifest.json"
        self.assertTrue(portal.is_file())
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["count"], len(overlays))
        for item in manifest["projects"]:
            for key in ("wiki_path", "llms_path", "graph_path"):
                self.assertTrue((self.out / item[key]).is_file(), (item["project"], key))
        pages = [portal]

        for ov in overlays:
            name = ov["project"]
            self.assertIn(name, projects)
            verif = wiki.verify_overlay(projects[name], ov)
            self.assertGreater(verif["total"], 0)
            self.assertEqual(verif["passed"], verif["total"])
            page = self.out / "wiki" / name / "index.html"
            llms = self.out / "wiki" / name / "llms.txt"
            self.assertTrue(page.is_file())
            self.assertTrue(llms.is_file())
            pages.append(page)

            text = page.read_text(encoding="utf-8")
            self.assertIn('id="wiki-map-data"', text)
            self.assertIn('class="mermaid"', text)
            self.assertIn("源码事实", text)
            self.assertIn("业务解读", text)
            self.assertIn(f"{verif['passed']}/{verif['total']}", text)

        home_html_text = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="wiki"', home_html_text)
        self.assertIn('href="wiki/index.html"', home_html_text)
        self.assertIn('href="wiki/healthchecks/index.html"', home_html_text)
        self.assertIn('href="wiki/mealie/index.html"', home_html_text)

        for page in pages:
            text = page.read_text(encoding="utf-8")
            no_script = re.sub(r"<script.*?</script>", "", text, flags=re.S)
            with self.subTest(page=str(page.relative_to(self.out))):
                self.assertEqual(len(re.findall(r"<h1\b[^>]*>", no_script)), 1)
                self.assertNotIn("{{", no_script)
                # A shop has routes such as "/home/content"; no path of this
                # machine or a home directory may be there.
                self.assertNotIn(str(ROOT), no_script)
                self.assertNotRegex(no_script, r"/home/(?:runner|user|claude)\b|/tmp/|file://")
                for link in re.findall(r'(?:href|src)="([^"]+)"', no_script):
                    path, _, anchor = unquote(html.unescape(link)).partition("#")
                    if "://" in path or anchor.startswith("/"):
                        continue
                    target = (page.parent / path).resolve() if path else page
                    self.assertTrue(target.is_file(), f"broken link {link} in {page}")
                    if anchor:
                        self.assertIn(f'id="{anchor}"', target.read_text(encoding="utf-8"),
                                      f"missing anchor #{anchor} in {target}")

        # Every diagram has the entry's real handler, and a table hangs only on
        # a function that gets to it.
        for ov in overlays:
            idx = wiki.GraphIndex(projects[ov["project"]])
            for chain in ov["featured_chains"]:
                ei, erow = idx.entry_by_id[chain["entry_id"]]
                info = idx.entry_chain(ei)
                code = wiki._chain_mermaid(idx, erow, info)
                with self.subTest(entry=chain["entry_id"]):
                    self.assertEqual(info["handlers"][0]["way"], "handler")
                    self.assertIn(f'H0["{wiki._mermaid_label(info["handlers"][0]["name"], 40)}"]', code)
                    steps = {f"{letter}{n}": step["ci"]
                             for letter, kind in (("H", "handlers"), ("P", "depends"), ("M", "middleware"))
                             for n, step in enumerate(info[kind])}
                    tables = dict(re.findall(r'  (T\d+)\[\("(写|读): ', code))
                    names = dict(re.findall(r'  (T\d+)\[\("(.*?)"\)\]', code))
                    for source, target in re.findall(r"  (\w+) (?:-->|-\.->) (T\d+)", code):
                        if source == "E0":
                            continue
                        way = "writes" if tables[target] == "写" else "reads"
                        reached = idx.tables_reached(idx.offsets["code"] + steps[source])
                        self.assertTrue(any(
                            w == way and names[target] == wiki._mermaid_label(
                                f"{tables[target]}: {idx.biz_name(t)[0]} ({t})", 32)
                            for w, t in reached), (source, names[target]))
        recipe = next(html.unescape(p) for p in re.findall(
            r'<pre class="mermaid">(.*?)</pre>',
            (self.out / "wiki" / "mealie" / "index.html").read_text(encoding="utf-8"), re.S)
            if "recipes/create/url" in p)
        self.assertIn("RecipeController.parse_recipe_url", recipe)
        written = re.findall(r'  (T\d+)\[\("写: ', recipe)
        self.assertTrue(written)
        for tid in written:  # the login check writes nothing
            self.assertRegex(recipe, rf"  H0 -\S+ {tid}\b")
        css = (ROOT / "site" / "templates" / "wiki.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.wiki-entry-list li\[hidden\]\s*\{\s*display: none")

        # Arrows between layers follow the code: callers point at what they call.
        idx = wiki.GraphIndex(projects["mealie"])
        ov = next(o for o in overlays if o["project"] == "mealie")
        arch = wiki._arch_mermaid(idx, ov)
        arrows = re.findall(r"  (L\d) -->\|[^|]*\| (L\d)", arch)
        self.assertEqual(arrows, [("L0", "L1"), ("L0", "L2"), ("L1", "L2")])  # none to the front end, L3
        self.assertEqual(set(re.findall(r"  (L\d) -\.-> D\d", arch)), {"L2"})
        self.assertEqual(wiki.layer_of("a/b/c.py", [["a"], ["a/b"]]), 1)
        self.assertEqual(wiki.layer_of("ab/c.py", [["a"]]), -1)

        # Negative tests: verify_overlay must fail on missing file, table, or entry_id
        hc_graph = projects["healthchecks"]
        hc_ov = next(o for o in overlays if o["project"] == "healthchecks")
        bad_file = json.loads(json.dumps(hc_ov))
        bad_file["domains"][0]["key_files"].append("hc/api/does_not_exist.py")
        with self.assertRaises(ValueError):
            wiki.verify_overlay(hc_graph, bad_file)

        bad_table = json.loads(json.dumps(hc_ov))
        bad_table["domains"][0]["tables"].append("no_such_table")
        with self.assertRaises(ValueError):
            wiki.verify_overlay(hc_graph, bad_table)

        bad_entry = json.loads(json.dumps(hc_ov))
        bad_entry["featured_chains"][0]["entry_id"] = "endpoint:GET /no-such-route"
        with self.assertRaises(ValueError):
            wiki.verify_overlay(hc_graph, bad_entry)


if __name__ == "__main__":
    unittest.main()
