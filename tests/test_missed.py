"""Endpoints a project declares in its own way, and what is said where
some may be missing."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb import chain, facts
from reqkb.cli import main
from reqkb.missed import incomplete
from reqkb.releases import Release

URLS = "from django.urls import include, path, re_path\nfrom site1 import views\n"
VIEWS = ("from django.views import View\n"
         "def show(request): pass\ndef change(request): pass\ndef other(request): pass\n"
         "class Page(View):\n    def get(self, request): pass\n")


def read(urls: str, **files: str) -> dict:
    return chain.chains_of({
        "site1/__init__.py": "", "site1/settings.py": "ROOT_URLCONF = 'site1.urls'\n",
        "site1/views.py": VIEWS, "site1/urls.py": URLS + urls,
        **{f"site1/{name}.py": text for name, text in files.items()}})


def served(data: dict) -> dict[str, str | None]:
    return {f"{r['method']} {r['url']}": None if r["handler"] is None else data["steps"][r["handler"]]["name"]
            for r in data["routes"]}


class Lists(unittest.TestCase):
    """What ends up in ``urlpatterns``."""

    def check(self, expected: dict[str, str | None], urls: str, **files: str) -> dict:
        data = read(urls, **files)
        self.assertEqual(served(data), expected)
        self.assertIsNone(incomplete(data))
        return data

    def test_the_root_takes_it_from_another_file(self):
        for line in ("from site1.web import urlpatterns\n", "from site1.web import *\n",
                     "from site1 import web\nurlpatterns = web.urlpatterns\n"):
            self.check({"ANY /a/": "show"}, line, web=URLS + "urlpatterns = [path('a/', views.show)]\n")

    def test_lists_with_names_in_any_file(self):
        self.check({"ANY /api/a/": "show", "ANY /api/b/": "change", "ANY /c/": "other"}, (
            "from site1 import more\nOWN = [path('a/', views.show), *more.some_patterns]\n"
            "urls = [path('api/', include(OWN))]\nurls.extend([path('c/', views.other)])\n"
            "urlpatterns = list(urls)\n"), more=URLS + "some_patterns = [path('b/', views.change)]\n")

    def test_a_function_that_gives_a_list(self):
        made = ("def made(short=False):\n    shared = [path('a/', views.show)]\n    if short:\n"
                "        return shared\n    return shared + [path('b/', views.change)]\n")
        self.check({"ANY /x/a/": "show", "ANY /y/a/": "show", "ANY /y/b/": "change"}, made + (
            "urlpatterns = [path('x/', include(made(short=True))), path('y/', include(made()))]\n"))

    def test_a_function_that_makes_an_address_for_each_method(self):
        data = self.check(
            {"GET /api/a": "show", "PATCH /api/a": "change", "POST /api/b": "other"},
            "from site1.rest import rest_path\n"
            "api = [\n    rest_path('a', GET=views.show, PATCH=views.change),\n"
            "    rest_path('b', POST=(views.other, {'open'})),\n]\nurlpatterns = [path('api/', include(api))]\n",
            rest=("from django.urls import path\ndef dispatch(request, **kwargs): pass\n"
                  "def rest_path(route, **handlers):\n    return path(route, dispatch, handlers)\n"))
        self.assertEqual({(r["path"], r["line"]) for r in data["routes"]}, {("site1/urls.py", 5), ("site1/urls.py", 6)})
        for route in data["routes"]:  # whoever is asked first runs as well
            self.assertIn("dispatch", [data["steps"][a["to"]]["name"] for a in route["around"]])

    def test_a_function_given_a_view_class(self):
        self.check({"GET /v1/a/": "Page.get"}, (
            "def page(name, view):\n    return path(f'v1/{name}/', view.as_view())\n"
            "urlpatterns = [page('a', views.Page)]\n"))

    def test_text_cut_from_a_constant(self):
        self.check({"ANY /api/0/a/": "show"}, (
            "import re\nBASE = '/api/0'\nurlpatterns = [\n"
            "    re_path(rf\"^{re.escape(BASE.removeprefix('/'))}/\", include([re_path(r'^a/$', views.show)]))]\n"))

    def test_files_that_import_the_list_from_each_other(self):
        for web in ("from site1.urls import urlpatterns\n", "from site1.urls import *\n"):
            self.check({"ANY /a/": "show"}, (
                "urlpatterns = [path('a/', views.show)]\nfrom site1.web import urlpatterns\n"), web=web)

    def test_an_empty_list(self):
        self.check({"ANY /a/": "show"}, (
            "urlpatterns = [path('a/', views.show), path('b/', include('site1.web'))]\n"), web="urlpatterns = []\n")

    def test_a_list_put_in_itself(self):
        self.check({"ANY /a/": "show", "ANY /b/": "change"}, (
            "from django.conf import settings\nurlpatterns = [path('a/', views.show)]\n"
            "urlpatterns = [path('', include((urlpatterns, 'app')))]\nurlpatterns += [path('b/', views.change)]\n"
            "if settings.PREFIX:\n    urlpatterns = [path(settings.PREFIX, include(urlpatterns))]\n"))


class Told(unittest.TestCase):
    def places(self, data: dict) -> list[str]:
        return (incomplete(data) or {"declarations": {"places": []}})["declarations"]["places"]

    def test_what_is_put_together_at_run_time(self):
        data = read("from site1.hooks import HOOKS\nurlpatterns = [path('a/', views.show)]\n"
                    "urlpatterns += [one for hook in HOOKS for one in hook.found]\n"
                    "for name in HOOKS:\n    urlpatterns += [path('', include(f'{name}.urls'))]\n",
                    hooks="HOOKS = load()\n")
        self.assertEqual(served(data), {"ANY /a/": "show"})
        self.assertEqual(self.places(data), ["site1/urls.py:5", "site1/urls.py:7"])
        self.assertIn("没列出不等于没有影响", chain.summary(data))

    def test_a_list_from_nowhere(self):
        self.assertEqual(self.places(read("urlpatterns = load()\n")), ["site1/urls.py:3"])

    def test_a_list_that_a_setting_replaces(self):
        data = read("urlpatterns = [path('a/', views.show)]\nif settings.PLUGINS:\n    urlpatterns = load()\n")
        self.assertEqual(served(data), {"ANY /a/": "show"})
        self.assertEqual(self.places(data), ["site1/urls.py:5"])
        self.assertIsNone(incomplete(read(
            "from rest_framework.urlpatterns import format_suffix_patterns\n"
            "urlpatterns = [path('a/', views.show)]\nurlpatterns = format_suffix_patterns(urlpatterns)\n")))

    def test_addresses_no_list_leads_to(self):
        data = read("urlpatterns = [path('a/', views.show)]\n",
                    lost=URLS + "found = [path('b/', views.change)]\n",
                    files="from django.core.files.storage import default_storage\nx = default_storage.url('a')\n")
        self.assertEqual(self.places(data), ["site1/lost.py:3"])

    def test_tests_and_other_packages_are_no_reason(self):
        data = read("from django.conf.urls.static import static\nimport toolbar\n"
                    "urlpatterns = [path('a/', views.show), *toolbar.urls()] + static('/m/')\n",
                    test_urls=URLS + "found = [path('b/', views.change)]\n")
        self.assertIsNone(incomplete(data))

    def test_a_framework_that_is_not_supported(self):
        data = read("urlpatterns = [path('a/', views.show)]\n",
                    schema="import graphene\nclass Query(graphene.ObjectType): pass\n")
        self.assertIn("GraphQL（graphene），还不支持，它的接口没有收录（site1/schema.py:2）", incomplete(data)["text"])
        # A client is no server.
        self.assertIsNone(incomplete(chain.chains_of({"a.py": "import aiohttp\naiohttp.ClientSession()\n"})))

    def test_no_endpoint_at_all(self):
        self.assertIn("用到了 Flask，但没有找到接口",
                      incomplete(chain.chains_of({"a.py": "from flask import g\n"}))["text"])

    def test_a_router_made_in_an_unknown_way(self):
        data = chain.chains_of({"a.py": "import fastapi\nfrom b import make\nrouter = make()\n"
                                        "@router.get('/x')\ndef x(): pass\n", "b.py": "def make(): return load()\n"})
        self.assertEqual(self.places(data), ["a.py:4"])


class Everywhere(unittest.TestCase):
    """The same is said wherever an answer is given."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        Repo(cls.root).commit("PRD-1 hooks", {  # no endpoint is found
            "site1/urls.py": "from django.urls import path\n", "site1/views.py": VIEWS})

    def run_cli(self, *args: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main([*args, "--repo", str(self.root)])
        return out.getvalue()

    def test_commands_and_json(self):
        for ask in (("impact", "site1/views.py:show"), ("chain", "/a/"), ("chain",)):
            self.assertIn("接口可能没找全", self.run_cli(*ask), ask)
            answer = json.loads(self.run_cli(*ask, "--json"))
            self.assertIn("用到了 Django", answer["incomplete"]["text"], ask)

    def test_pages(self):
        for command in ("chain", "trace"):
            page = self.root / f"{command}.html"
            self.run_cli(command, "--out", str(page))
            self.assertIn("接口可能没找全", page.read_text(encoding="utf-8"))

    def test_releases(self):
        out = self.root / "one.jsonl"
        self.run_cli("export", "--system", "s", "--release", "1", "--commit", "HEAD", "--out", str(out))
        rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
        answer = Release(rows).impact("site1/views.py:show")
        self.assertEqual(answer["not_told"]["framework"], 1)
        self.assertIn("用到了 Django，但没有找到接口", answer["incomplete"]["text"])
        self.assertNotIn("incomplete", Release([r for r in rows if r.get("reason") != "framework"]).impact("show"))
        self.assertEqual(rows[0]["schema"], facts.SCHEMA)


if __name__ == "__main__":
    unittest.main()
