"""Who uses what in JavaScript and TypeScript, across files."""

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

from reqkb.atoms import Snapshot, build_snapshot
from reqkb.cli import main
from reqkb.treesitter import OptionalLanguageError, load_language
from reqkb.tsproject import Places, read_config

LANGUAGES = ("javascript", "typescript")
try:
    for _name in LANGUAGES:
        load_language(_name)
    HAS_PARSERS = True
except OptionalLanguageError:
    HAS_PARSERS = False


class Configs(unittest.TestCase):
    def test_settings_with_comments(self):
        self.assertEqual(read_config('{// a\n"a": "x//y", /* b */ "b": [1, 2,], }'),
                         {"a": "x//y", "b": [1, 2]})
        self.assertEqual(read_config("{broken"), {})
        self.assertEqual(read_config("[1]"), {})

    def test_where_modules_are(self):
        paths = {"web/src/a.ts", "web/src/lib/b.tsx", "web/src/lib/index.ts", "web/src/c.js",
                 "packages/core/src/index.ts", "packages/core/src/deep/x.ts", "packages/ui/main.ts",
                 "plain/src/d.js", "packages/typed/types/index.d.ts", "packages/typed/types/only.d.ts",
                 "packages/typed/code/index.ts"}
        places = Places(paths, {
            "web/package.json": {"name": "web", "imports": {"#own/*": "./src/*.ts"}},
            "web/tsconfig.json": {"extends": "./tsconfig.base.json"},
            "web/tsconfig.base.json": {"compilerOptions": {"paths": {"@/*": ["./src/*"]}}},
            "packages/core/package.json": {"name": "@x/core", "main": "./dist/index.js", "exports": {
                ".": {"import": "./dist/index.js"}, "./*": "./dist/*.js"}},
            "packages/ui/package.json": {"name": "ui", "main": "main.ts"},
            "packages/typed/package.json": {"name": "typed", "exports": {
                ".": {"types": "./types/index.d.ts", "import": "./code/index.ts"}, "./only": "./types/only.d.ts"}},
            "plain/package.json": {}})
        self.assertEqual(places.settings.keys(), {"web"})
        for module, path, expected in (
                ("./lib/b", "web/src/a.ts", "web/src/lib/b.tsx"),
                ("./lib", "web/src/a.ts", "web/src/lib/index.ts"),
                ("./a.js", "web/src/c.js", "web/src/a.ts"),
                ("..", "web/src/lib/b.tsx", None),
                (".", "web/src/lib/b.tsx", "web/src/lib/index.ts"),
                ("@/lib/b", "web/src/a.ts", "web/src/lib/b.tsx"),
                ("#own/a", "web/src/c.js", "web/src/a.ts"),
                ("@x/core", "web/src/a.ts", "packages/core/src/index.ts"),
                ("@x/core/deep/x", "web/src/a.ts", "packages/core/src/deep/x.ts"),
                ("ui", "web/src/a.ts", "packages/ui/main.ts"),
                ("typed", "web/src/a.ts", "packages/typed/code/index.ts"),
                ("typed/only", "web/src/a.ts", "packages/typed/types/only.d.ts"),
                ("@/d", "plain/src/e.js", "plain/src/d.js"),
                ("react", "web/src/a.ts", None), ("../../../x", "web/src/a.ts", None)):
            with self.subTest(module):
                self.assertEqual(places.find(module, path), expected)


@unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
class Uses(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        self.repo = Repo(self.root)
        self.db = str(Path(tmp.name) / "index.sqlite")

    def links(self, files: dict[str, str]) -> set[tuple[str, str, str]]:
        """(file and name using, file and name used, way) between files."""
        self.repo.commit("x", files)
        build_snapshot(str(self.root), self.db, languages=LANGUAGES)
        return self.stored()

    def stored(self) -> set[tuple[str, str, str]]:
        with Snapshot(self.db) as snapshot:
            return {(f"{s['path']}:{s['qualname']}", f"{t['path']}:{t['qualname']}", link["via"])
                    for path in [r["path"] for r in snapshot.files("ok")]
                    for atom in snapshot.in_file(path)
                    for link in snapshot.uses([atom["id"]], forward=True)
                    if (s := snapshot.atom(link["source"]))
                    and (t := snapshot.atom(link["target"])) and s["path"] != t["path"]}

    def test_imports_and_exports(self):
        found = self.links({
            "a.ts": "export function one() {}\nexport const two = () => 1;\nfunction three() {}\n"
                    "export { three as drei };\nexport default class Four {}\n",
            "index.ts": "export * from './a';\nexport { default as Vier } from './a';\n"
                        "export * as all from './a.js';\n",
            "b.ts": "import Four, { one as uno, drei } from './a';\n"
                    "import { two, Vier, all } from '.';\n"
                    "export function run() { uno(); drei(); two(); new Four(); all.two(); }\n"
                    "export const hold = Vier;\n",
            "c.ts": "import * as a from './a';\n"
                    "function one() {}\n"
                    "export function own(two: number) { one(); return two; }\n"
                    "export function far() { a.one(); }\n",
            "d.ts": "export async function late() { const { one } = await import('./a'); one(); }\n"})
        self.assertEqual(found, {
            ("b.ts:run", "a.ts:one", "call"), ("b.ts:run", "a.ts:three", "call"),
            ("b.ts:run", "a.ts:two", "call"), ("b.ts:run", "a.ts:Four", "call"),
            ("b.ts:hold", "a.ts:Four", "reference"), ("c.ts:far", "a.ts:one", "call"),
            ("d.ts:late", "a.ts:one", "call")})

    def test_methods_follow_types(self):
        found = self.links({
            "store.ts": "export interface Reader { read(): string }\n"
                        "export class Base { close() {} }\n"
                        "export class Store extends Base implements Reader {\n"
                        "  static open(): Store { return new Store(); }\n"
                        "  read() { return ''; }\n"
                        "  get size() { return 1; }\n}\n"
                        "export function make() { return { load() {}, save: () => 1 }; }\n",
            "use.ts": "import { Store, make, type Reader } from './store';\n"
                      "export class Service {\n"
                      "  private other = new Store();\n"
                      "  constructor(private readonly store: Store) {}\n"
                      "  go() { this.store.read(); this.other.close(); }\n}\n"
                      "export function typed(s: Store | null, r: Reader) { s?.read(); return r; }\n"
                      "export function opened() { const s = Store.open(); s.close(); }\n"
                      "export function made() { const { save } = make(); save(); make().load(); }\n"
                      "export function shadow(Store: any) { Store.open(); }\n"})
        self.assertLessEqual({
            ("use.ts:Service.go", "store.ts:Store.read", "call"),
            ("use.ts:Service.go", "store.ts:Base.close", "call"),
            ("use.ts:Service.constructor", "store.ts:Store", "reference"),
            ("use.ts:typed", "store.ts:Store.read", "call"),
            ("use.ts:typed", "store.ts:Reader", "reference"),
            ("use.ts:opened", "store.ts:Store.open", "call"),
            ("use.ts:opened", "store.ts:Base.close", "call"),
            ("use.ts:made", "store.ts:make.save", "call"),
            ("use.ts:made", "store.ts:make.load", "call")}, found)
        self.assertFalse([link for link in found if link[0] == "use.ts:shadow"])

    def test_objects_types_and_components(self):
        found = self.links({
            "api.ts": "const list = () => 1;\nfunction drop() {}\n"
                      "export const api = { list, users: { find() {} } };\n"
                      "export default { drop };\n"
                      "export enum Color { Red }\nexport type Row = { id: string };\n"
                      "export const LIMIT = 3;\n",
            "Card.tsx": "export const Card = () => <div/>;\n",
            "App.tsx": "import own, { api, Color, LIMIT, type Row } from './api';\n"
                       "import { Card } from './Card';\n"
                       "export function App() { api.list(); api.users.find(); own.drop();\n"
                       "  return <Card a={Color.Red} b={LIMIT}/>; }\n"
                       "export const rows = [] satisfies Row[];\n"
                       "export const label = { Card: 1, api: 2 };\n"})
        self.assertEqual(found, {
            ("App.tsx:App", "api.ts:list", "call"), ("App.tsx:App", "api.ts:drop", "call"),
            ("App.tsx:App", "api.ts:api.users.find", "call"),
            ("App.tsx:App", "api.ts:api", "reference"),
            ("App.tsx:App", "api.ts:default", "reference"),
            ("App.tsx:App", "api.ts:Color", "reference"),
            ("App.tsx:App", "api.ts:LIMIT", "reference"),
            ("App.tsx:App", "Card.tsx:Card", "call"),
            ("App.tsx:rows", "api.ts:Row", "reference")})

    def test_classes_with_decorators(self):
        found = self.links({
            "service.ts": "export const Injectable = () => (t: any) => t;\n"
                          "@Injectable()\nexport class Users {\n  find() {}\n}\n",
            "module.ts": "import { Users, Injectable } from './service';\n"
                         "@Injectable({ providers: [Users] })\nexport class Main {\n"
                         "  @Injectable()\n  all(u: Users) { return u.find(); }\n}\n"})
        self.assertLessEqual({
            ("module.ts:Main", "service.ts:Injectable", "decorator"),
            ("module.ts:Main", "service.ts:Users", "reference"),
            ("module.ts:Main.all", "service.ts:Injectable", "decorator"),
            ("module.ts:Main.all", "service.ts:Users.find", "call")}, found)
        with Snapshot(self.db) as snapshot:
            self.assertEqual([(a["qualname"], a["type"], a["start_line"], a["end_line"])
                              for a in snapshot.in_file("module.ts") if a["type"] != "script"],
                             [("Main", "class", 2, 6), ("Main.all", "method", 4, 5)])

    def test_older_ways_and_other_files(self):
        found = self.links({
            "lib.js": "function a() {}\nexports.b = function () {};\nexports.a = a;\n",
            "whole.js": "function Tool() {}\nTool.prototype.run = function () {};\n"
                        "module.exports = { a() {}, Tool };\n",
            "use.js": "const lib = require('./lib');\nconst { a, Tool } = require('./whole');\n"
                      "function go() { lib.a(); lib.b(); a(); new Tool().run(); }\n"
                      "module.exports = go;\n",
            "types.d.ts": "type Binding = { id: string };\ndeclare global { interface Env { X: string } }\n",
            "needs.ts": "export function f(env: Binding) { return env; }\n",
            "page.js": "function shared() {}\nwindow.Pop = function () {};\n",
            "other.js": "shared();\nPop();\n",
            "View.vue": "<template>\n  <p/>\n</template>\n<script setup lang=\"ts\">\n"
                        "import { f } from './needs'\nconst x = f({ id: '' })\n</script>\n"})
        self.assertEqual(found, {
            ("use.js:go", "lib.js:a", "call"), ("use.js:go", "lib.js:b", "call"),
            ("use.js:go", "whole.js:a", "call"), ("use.js:go", "whole.js:Tool", "call"),
            ("use.js:go", "whole.js:Tool.run", "call"),
            ("needs.ts:f", "types.d.ts:Binding", "reference"),
            ("other.js:<module>", "page.js:shared", "call"),
            ("other.js:<module>", "page.js:Pop", "call"),
            ("View.vue:x", "needs.ts:f", "call")})
        with Snapshot(self.db) as snapshot:
            self.assertEqual([(a["qualname"], a["start_line"]) for a in snapshot.in_file("View.vue")
                              if a["type"] != "script"], [("x", 6)])

    def test_a_whole_file_that_is_a_function(self):
        self.assertEqual(self.links({
            "send.js": "module.exports = function () {};\n",
            "use.js": "const send = require('./send');\nfunction go() { send(); }\n"}),
            {("use.js:go", "send.js:default", "call")})

    def test_settings_under_another_name(self):
        self.assertEqual(self.links({
            "package.json": "{}", "tsconfig.json": '{"extends": "./config/compiler"}',
            "config/compiler.json": '{"extends": "../base.json"}',
            "base.json": '{"compilerOptions": {"paths": {"%/*": ["./code/*"]}}}',
            "code/a.ts": "export function a() {}\n",
            "code/b.ts": "import { a } from '%/a';\nexport function b() { a(); }\n"}),
            {("code/b.ts:b", "code/a.ts:a", "call")})

    def test_a_base_from_another_file(self):
        self.assertEqual(self.links({
            "tsconfig.json": '{"extends": "./config/base.json", "compilerOptions": {"paths": {"@/*": ["*"]}}}',
            "config/base.json": '{"compilerOptions": {"baseUrl": "../src"}}',
            "src/a.ts": "export function a() {}\n",
            "main.ts": "import { a } from '@/a';\nexport function b() { a(); }\n"}),
            {("main.ts:b", "src/a.ts:a", "call")})

    def test_a_vue_script_on_one_line(self):
        self.assertEqual(self.links({
            "a.ts": "export function a() {}\n",
            "V.vue": "<script setup lang=\"ts\">import { a } from './a'; const f = () => a();</script>\n<template/>\n"}),
            {("V.vue:f", "a.ts:a", "call")})

    def test_a_kept_file_gives_the_same(self):
        self.links({
            "a.ts": "export class A { b() {} }\nexport const c = { d: () => 1 };\n",
            "b.ts": "import { A, c } from './a';\nexport function e(a: A) { a.b(); c.d(); }\n"})
        self.repo.commit("y", {"z.ts": "export {};\n"})
        counts = build_snapshot(str(self.root), self.db, languages=LANGUAGES)
        self.assertEqual(counts, {"read": 1, "reused": 2})
        reused = self.stored()
        build_snapshot(str(self.root), self.db, languages=LANGUAGES, reuse=False)
        self.assertEqual(self.stored(), reused)
        self.assertIn(("b.ts:e", "a.ts:c.d", "call"), reused)

    def run_cli(self, *args: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main([*args, "--repo", str(self.root)])
        return out.getvalue()

    def test_questions_about_a_project(self):
        self.repo.commit("PRD-1 save", {
            "package.json": json.dumps({"name": "x", "scripts": {"seed": "tsx scripts/seed.ts"}}),
            "src/main.ts": "/** Starts it. */\nimport { save } from './save';\n\nsave();\n",
            "src/save.ts": "export function save() {}\n", "src/unused.ts": "export const u = 1;\n",
            "scripts/seed.ts": "import '../src/unused';\nimport { save } from '../src/save';\nsave();\n",
            "src/save.test.ts": "import { save } from './save';\nit('saves', () => { save(); });\n"})
        unread = self.run_cli("impact", "src/save.ts")
        self.assertIn("--language typescript", unread)
        self.repo.commit("add settings", {"reqkb.json": json.dumps({
            "languages": ["typescript"], "entries": {"src/main.ts": "x"}, "capabilities": [],
            "requirements": {}})})
        answer = json.loads(self.run_cli("impact", "src/save.ts", "--json"))
        self.assertTrue(answer["analysed"])
        self.assertEqual(answer["state"], "on")
        self.assertEqual([u["path"] for u in answer["used_by"]["code"]],
                         ["scripts/seed.ts", "src/main.ts"])
        self.assertEqual([u["path"] for u in answer["used_by"]["tests"]], ["src/save.test.ts"])
        states = {p: json.loads(self.run_cli("impact", p, "--json"))["state"]
                  for p in ("scripts/seed.ts", "src/unused.ts")}
        self.assertEqual(states, {"scripts/seed.ts": "alone", "src/unused.ts": "alone"})
        # Taking a type from a file does not run it.
        self.repo.commit("types", {
            "src/main.ts": "/** Starts it. */\nimport type { Late } from './late';\nimport { Row } from './rows';\n"
                           "import { type Other, now } from './now';\nimport './both';\n"
                           "now(null as unknown as Late | Row | Other);\n",
            "src/late.ts": "import './deep';\nexport class Late {}\n", "src/deep.ts": "export const d = 1;\n",
            "src/both.ts": "import './start';\nexport { v } from './value';\nexport interface Both { a: 1 }\n",
            "src/start.ts": "export const s = 1;\n", "src/value.ts": "export const v = 1;\n",
            "src/rows.ts": "import type { Late } from './late';\nexport interface Row { a: Late }\n",
            "src/now.ts": "export type Other = 1;\nexport function now(a: any) {}\n"})
        states = {p: json.loads(self.run_cli("impact", f"src/{p}.ts", "--json"))
                  for p in ("late", "deep", "rows", "now", "both", "start", "value")}
        self.assertEqual({p: a["state"] for p, a in states.items()},
                         {"late": "off", "deep": "off", "rows": "on", "now": "on",
                          "both": "on", "start": "on", "value": "on"})
        self.assertEqual([u["path"] for u in states["late"]["used_by"]["code"]],
                         ["src/main.ts", "src/rows.ts"])
        self.assertIn("Starts it.", self.run_cli("impact", "src/main.ts"))


if __name__ == "__main__":
    unittest.main()
