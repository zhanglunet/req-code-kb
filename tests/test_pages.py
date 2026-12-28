"""From the pages of a front end, over its requests, to the endpoints."""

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
from test_typescript import HAS_PARSERS, LANGUAGES

from reqkb import chain, requests
from reqkb.affected import mark
from reqkb.atoms import Snapshot, build_snapshot
from reqkb.cli import main
from reqkb.interfaces import DYNAMIC
from reqkb.sqltables import HOLE

SERVER = """import { Hono } from "hono";
const app = new Hono();
app.get("/api/users", (c) => c.env.DB.prepare("SELECT * FROM users").all());
app.post("/api/users", (c) => c.env.DB.prepare("INSERT INTO users (id) VALUES (1)").run());
app.get("/api/users/:id", (c) => c.env.DB.prepare("SELECT * FROM users WHERE id = 1").first());
app.delete("/api/users/:id", (c) => c.env.DB.prepare("DELETE FROM users WHERE id = 1").run());
app.get("/api/notes/:id/text", (c) => c.env.DB.prepare("SELECT * FROM notes").all());
export default app;
"""
START = """import { createRoot } from "react-dom/client";
import App from "./App";
createRoot(document.getElementById("root")!).render(<App />);
"""


class Endpoints(unittest.TestCase):
    def find(self, methods, url, *routes):
        found = requests.Endpoints([{"method": m, "url": u, "kind": "http"} for m, u in routes])
        indexes, why = found.find(methods, url.replace("*", HOLE))
        return [" ".join(routes[i]) for i in indexes] or why

    def test_by_position(self):
        routes = (("GET", "/users/{id}"), ("GET", "/users/me"), ("DELETE", "/users/<int:id>"),
                  ("ANY", "/files/{path:*}"), ("GET", "/v{version}/x"))
        for methods, url, expected in (
                (["GET"], "/users/*", ["GET /users/{id}"]),
                (["GET"], "/users/me", ["GET /users/me"]),
                (["DELETE"], "/users/me", ["DELETE /users/<int:id>"]),
                (["GET"], "/users/*?full=1", ["GET /users/{id}"]),
                (["GET"], "/users/me*", ["GET /users/me"]),
                (["POST"], "/files/a/b", ["ANY /files/{path:*}"]),
                (["GET"], "*/users/me", ["GET /users/me"]),
                (["GET"], "http://localhost:8000/v2/x", ["GET /v{version}/x"]),
                (["PUT"], "/users/me", requests.NO_METHOD),
                (["GET"], "/nothing", requests.NO_ENDPOINT),
                (["GET"], "/a/logo.svg", requests.A_FILE),
                (["GET"], "*", requests.NO_ADDRESS),
                (["GET"], "https://example.com/users/me", requests.OTHER_SITE)):
            with self.subTest(url, methods=methods):
                self.assertEqual(self.find(methods, url, *routes), expected)
        self.assertEqual(self.find(["GET"], "/users", ("ANY", "")), requests.NO_ENDPOINT)
        # The root is an address too, unless something unknown is before it.
        for url, expected in (("/", ["GET /"]), ("/?a=1", ["GET /"]), ("*/", requests.NO_ADDRESS)):
            self.assertEqual(self.find(["GET"], url, *routes, ("GET", "/")), expected)
        self.assertEqual(self.find(["GET"], "/", *routes), requests.NO_ENDPOINT)
        self.assertEqual(requests.Endpoints([]).find(["GET"], "/users")[1], requests.NO_SERVER)

    def test_unknown_part(self):
        routes = [("GET", f"/{name}/list") for name in "abcdefghij"]
        self.assertEqual(self.find(["GET"], "/*/list", *routes[:3]), [" ".join(r) for r in routes[:3]])
        self.assertEqual(self.find(["GET"], "/*/list", *routes), requests.TOO_MANY)
        self.assertEqual(self.find(["GET"], "/a/list", ("GET", "/{path:*}"), ("GET", "/{x}/list")), ["GET /{x}/list"])


@unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
class Pages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        self.db = str(Path(tmp.name) / "index.sqlite")
        self.repo = Repo(self.root)

    def pages(self, files, server=SERVER):
        """Page -> the endpoints it reaches."""
        self.repo.commit("x", files | ({"server/index.ts": server} if server else {}))
        build_snapshot(str(self.root), self.db, languages=LANGUAGES)
        with Snapshot(self.db) as snapshot:
            self.data = chain.build_chains(snapshot)
        steps = self.data["steps"]
        return {r["url"]: sorted({steps[at]["name"] for at in chain.reach(self.data, r)
                                  if steps[at].get("kind") == requests.ENDPOINT})
                for r in self.data["routes"] if r["kind"] == "page"}

    def unmatched(self):
        return [(r["line"], r["method"], r["url"], r["why"]) for r in self.data["requests"]["unmatched"]]

    def calls(self, name):
        steps = self.data["steps"]
        return {steps[c["to"]]["name"]: (c["way"], c.get("event", "")) for s in steps if s["name"] == name
                for c in s["calls"]}

    def test_scripts_sharing_an_object(self):
        """Files put one after the other in a page meet on ``window``."""
        core = """(function (root) {
  function buildUrl(path, params) {
    var q = new URLSearchParams(params || {}).toString();
    return q ? path + "?" + q : path;
  }
  async function request(path, opts) {
    return (await fetch(path, { method: opts.method || "GET", body: opts.body })).json();
  }
  function get(path, params) { return request(buildUrl(path, params), {}); }
  function send(method, path, body) { return request(path, { method: method, body: body }); }
  root.AppUI = { api: {
    get: get, send: send,
    notes: function (params) { return get("/api/notes", params || {}); },
    rename: function (id, body) { return send("PATCH", "/api/notes/" + encodeURIComponent(id), body); },
  } };
})(%s);
"""
        page = """(function () {
  var U = window.AppUI;
  async function load() { await U.api.notes({ limit: 20 }); await U.api.get("/api/tags"); }
  document.querySelector("#save").addEventListener("click", async function () {
    await U.api.rename("a1", {});
    await odd.go("/api/tags");
    await odd.go("/api/profile");
  });
  load();
})();
"""
        server = "import { Hono } from 'hono';\nconst app = new Hono();\n" + "".join(
            f"app.{verb}('{url}', (c) => c.text(''));\n" for verb, url in (
                ("get", "/api/notes"), ("patch", "/api/notes/:id"), ("get", "/api/tags"), ("put", "/api/profile")))
        html = "<button id='save'></button>\n<script src='/a/core.js?v=1'></script>\n<script src='/a/page.js?v=2'></script>\n"
        for given in ("window", 'typeof globalThis !== "undefined" ? globalThis : this'):
            with self.subTest(given):
                found = self.pages({"public/index.html": html, "public/a/core.js": core % given,
                                    "public/a/page.js": page}, server)
                self.assertEqual(found, {"public/index.html": [
                    "GET /api/notes", "GET /api/tags", "PATCH /api/notes/{id}"]})
                # Only the address that no request in the file has.
                self.assertEqual(self.data["requests"], {"matched": 3, "unmatched": [], "unseen": [
                    {"path": "public/a/page.js", "line": 7, "url": "/api/profile"}]})
                self.assertIn("public/a/page.js:7  /api/profile", chain.summary(self.data))

    def test_plain_scripts(self):
        """Options put together with Object.assign, onclick, and later."""
        core = """(function (root) {
  async function rawFetch(path, opts) {
    return fetch(path, { method: opts.method || "GET", body: opts.body });
  }
  async function request(path, opts) {
    var o = opts || {};
    var res = await rawFetch(path, Object.assign({}, o, { token: "" }));
    return res.json();
  }
  function posted(path, opts) { return fetch(path, Object.assign({}, { method: "POST" }, {}, opts)); }
  root.U = { api: {
    list: function () { return request("/api/notes"); },
    patch: function (id, body) { return request("/api/notes/" + id, { method: "PATCH", body: body }); },
    archive: function (id) { return request("/api/notes/" + id + "/archive", { method: "PUT" }); },
    add: function () { return posted("/api/notes", {}); },
    drop: function () { return posted("/api/tags", { method: "DELETE" }); },
    odd: function () { return fetch("/api/tags", { method: pick() }); },
  } };
})(window);
"""
        page = """(function () {
  var b = document.querySelector("#b"), c = document.querySelector("#c");
  if (b) b.onclick = async function () { await U.api.patch("a1", {}); };
  function drop() { U.api.drop(); }
  c.onclick = drop;
  c.addEventListener("click", function () { setTimeout(function () { U.api.list(); }, 0); });
  window.onload = function () { U.api.add(); };
  c.onchange = () => U.api.archive("a1");
  c.oninput = () => U.api.odd();
})();
"""
        server = "import { Hono } from 'hono';\nconst app = new Hono();\n" + "".join(
            f"app.{verb}('{url}', (c) => c.text(''));\n" for verb, url in (
                ("get", "/api/notes"), ("post", "/api/notes"), ("get", "/api/notes/:id"), ("patch", "/api/notes/:id"),
                ("put", "/api/notes/:id/archive"), ("get", "/api/tags"), ("delete", "/api/tags"),
                ("get", "/archive")))
        found = self.pages({"public/index.html": "<script src='/core.js'></script>\n<script src='/page.js'></script>\n",
                            "public/core.js": core, "public/page.js": page}, server)
        self.assertEqual(found, {"public/index.html": [
            "DELETE /api/tags", "GET /api/notes", "GET /api/tags", "PATCH /api/notes/{id}", "POST /api/notes",
            "PUT /api/notes/{id}/archive"]})
        self.assertEqual(self.data["requests"], {"matched": 6, "unmatched": [], "unseen": []})
        self.assertEqual({way for way, _ in self.calls("odd").values()}, {"candidates"})  # any method
        self.assertEqual(self.calls("page.js"), {
            "b.onclick": ("event", "点击"), "drop": ("event", "点击"), "list": ("event", "点击"), "onload": ("call", ""),
            "c.onchange": ("event", "修改"), "c.oninput": ("event", "输入")})

    def test_react_router_and_buttons(self):
        found = self.pages({
            "src/main.tsx": START,
            "src/App.tsx": """import { lazy } from "react";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import Users from "./Users";
const One = lazy(() => import("./One"));
export default function App() {
  return <BrowserRouter><Routes>
    <Route path="/users" element={<Users />}>
      <Route path=":id" element={<One />} />
    </Route>
  </Routes></BrowserRouter>;
}
""",
            "src/Users.tsx": """import { useEffect } from "react";
export default function Users() {
  useEffect(() => { fetch("/api/users"); }, []);
  const add = async () => { await fetch("/api/users", { method: "POST" }); };
  return <button onClick={add}>添加</button>;
}
""",
            "src/One.tsx": """export default function One({ id }) {
  return <Row onRemove={() => fetch(`/api/users/${id}`, { method: "DELETE" })} />;
}
function Row({ onRemove }) { return <a onClick={onRemove}>x</a>; }
"""})
        self.assertEqual(found, {
            "/users": ["GET /api/users", "POST /api/users"],
            "/users/{id}": ["DELETE /api/users/{id}", "GET /api/users", "POST /api/users"],
            "src/main.tsx": []})
        self.assertEqual(self.calls("Users"), {
            "GET /api/users": ("request", ""), "Users.add": ("event", "点击“添加”")})
        page = next(r for r in self.data["routes"] if r["url"] == "/users")
        self.assertEqual({k: v["sure"] for k, v in chain.tables_of(self.data, page).items()}, {"users": True})
        text = chain.render(self.data, chain.look_up(self.data, "/users"))
        self.assertIn("[点击“添加”时]", text)
        self.assertIn("→ POST /api/users  server/index.ts:4（第 4 行）  [发请求]", text)
        self.assertIn("写表 users", text)

    def test_wrappers(self):
        found = self.pages({
            "src/main.tsx": START,
            "src/api.ts": """const BASE = "/api";
async function request(path: string, options: RequestInit = {}) {
  return (await fetch(`${BASE}${path}`, { credentials: "include", ...options })).json();
}
export const api = {
  list: () => request("/users"),
  remove: (id: string) => request("/users/" + id, { method: "DELETE" }),
};
export function useApi() {
  return { get: (path: string) => request(path) };
}
export function useRemove(path: string) {
  return useMutation({ mutationFn: () => request(path, { method: "DELETE" }) });
}
""",
            "src/App.tsx": """import { api, useApi, useRemove } from "./api";
export default function App() {
  const { get } = useApi();
  const remove = useRemove("/users/3");
  useQuery({ queryKey: ["n"], queryFn: () => get("/notes/3/text") });
  api.list();
}
"""})
        self.assertEqual(found, {"src/main.tsx": [
            "DELETE /api/users/{id}", "GET /api/notes/{id}/text", "GET /api/users"]})
        self.assertEqual(self.data["requests"], {"matched": 3, "unmatched": [], "unseen": []})
        self.assertEqual(self.calls("api.list")["GET /api/users"], ("request", ""))

    def test_axios(self):
        found = self.pages({
            "src/main.tsx": START,
            "src/App.tsx": """import axios from "axios";
const http = axios.create({ baseURL: "/api" });
export default function App() {
  http.get("/users");
  http.request({ url: "/users", method: "post" });
  axios.delete("/api/users/1");
  http.put("/users");
}
""",
            "other/main.ts": """import { createApp } from "vue";
import "./load";
import axios from "axios";
import { ask, send } from "./ask";
createApp({}).mount("#app");
const url = "/api/users";
axios(url, { method: "post" });
ask("/api/users/7");
send({ url: "/api/users/7", method: "delete" });
""",
            "other/ask.ts": """import axios from "axios";
export function ask(path: string) { return axios(path); }
export function send(config: any) { return axios(config); }
""",
            "other/load.ts": "fetch('/api/users');\n"})
        self.assertEqual(found["src/main.tsx"], ["DELETE /api/users/{id}", "GET /api/users", "POST /api/users"])
        self.assertEqual(found["other/main.ts"], [
            "DELETE /api/users/{id}", "GET /api/users", "GET /api/users/{id}", "POST /api/users"])
        self.assertEqual(self.unmatched(), [(7, "PUT", "/api/users", requests.NO_METHOD)])

    def test_unmatched_requests(self):
        self.pages({
            "src/main.tsx": START,
            "src/App.tsx": """export default function App({ address }) {
  fetch(address);
  fetch("/api/nothing");
  fetch("https://example.com/x");
  fetch("/logo.svg");
}
"""})
        self.assertEqual(self.unmatched(), [
            (3, "GET", "/api/nothing", requests.NO_ENDPOINT), (2, "GET", DYNAMIC, requests.NO_ADDRESS),
            (5, "GET", "/logo.svg", requests.A_FILE), (4, "GET", "https://example.com/x", requests.OTHER_SITE)])
        self.assertIn("src/App.tsx:3  GET /api/nothing（没有找到对应的后端接口）", chain.summary(self.data))
        self.assertIn("第 2 行的请求没有对上接口：GET 〈运行时确定〉（地址要运行时才知道）",
                      chain.render(self.data, chain.look_up(self.data, "src/main.tsx")))

    def test_vue(self):
        found = self.pages({
            "src/main.ts": """import { createApp } from "vue";
import App from "./App.vue";
import router from "./router";
createApp(App).use(router).mount("#app");
""",
            "src/router.ts": """import { createRouter } from "vue-router";
export default createRouter({ routes: [
  { path: "/", component: () => import("./Home.vue"), children: [] },
  { path: "/notes/:id", component: () => import("./Note.vue") },
] });
""",
            "src/App.vue": "<script setup>\nfetch('/api/users')\n</script>\n<template><router-view /></template>\n",
            "src/Home.vue": """<script setup lang="ts">
import OneUser from "./OneUser.vue"
const add = () => fetch("/api/users", { method: "POST" })
</script>
<template>
  <one-user />
  <button @click="add">添加</button>
</template>
""",
            "src/OneUser.vue": """<script>
export default { methods: { remove() { fetch("/api/users/1", { method: "DELETE" }) } } }
</script>
<template><a @click.prevent="remove()">x</a></template>
""",
            "src/Note.vue": "<script setup>\nfetch(`/api/notes/${props.id}/text`)\n</script>\n"})
        self.assertEqual(found, {
            "/": ["DELETE /api/users/{id}", "POST /api/users"], "/notes/{id}": ["GET /api/notes/{id}/text"],
            "src/main.ts": ["GET /api/users"]})
        self.assertEqual(self.calls("Home.vue"), {"add": ("event", "点击“添加”"), "OneUser.vue": ("render", "")})

    def test_next(self):
        found = self.pages({
            "package.json": '{"dependencies": {"next": "15"}}',
            "app/layout.tsx": "export default function Layout() { fetch('/api/items'); return null; }\n",
            "app/(main)/items/[id]/page.tsx": """import { Item } from "../Item";
export default function Page() { return <Item />; }
""",
            "app/(main)/items/Item.tsx": """export function Item() { fetch("/api/items", { method: "POST" }); }
""",
            "app/api/items/route.ts": """import { sql } from "@vercel/postgres";
export async function GET() { return sql`SELECT * FROM items`; }
export async function POST() { return sql`INSERT INTO items (id) VALUES (1)`; }
"""}, server="")
        self.assertEqual(found, {"/items/{id}": ["GET /api/items", "POST /api/items"]})

    def test_plain_page_and_python_server(self):
        found = self.pages({
            "web/index.html": """<h1>x</h1>
<button onclick="load(3)">看</button>
<script type="module" src="/app.js"></script>
""",
            "web/plain.html": "<p>no script</p>\n",
            "web/more.js": """document.getElementById("all").addEventListener("click", () => fetch("/api/posts"));
""",
            "web/app.js": """import "./more.js";
async function load(id) { await fetch("/api/posts/" + id + "/read", { method: "POST" }); }
""",
            "server.py": """from fastapi import FastAPI
app = FastAPI()
@app.get("/api/posts")
def posts(db):
    db.execute("SELECT * FROM posts")
@app.post("/api/posts/{post_id}/read")
def read(post_id, db):
    db.execute("UPDATE posts SET seen = 1")
"""}, server="")
        self.assertEqual(found, {"web/index.html": ["GET /api/posts", "POST /api/posts/{post_id}/read"]})
        page = next(r for r in self.data["routes"] if r["kind"] == "page")
        self.assertEqual({k: sorted(v["how"]) for k, v in chain.tables_of(self.data, page).items()},
                         {"posts": ["read", "write"]})

    def test_what_a_component_is_given_counts_where_it_is_given(self):
        found = self.pages({
            "src/main.tsx": START.replace("App", "A").replace("./A", "./a"),
            "src/a.tsx": """import { Retry } from "./retry";
export default function A() { return <Retry onRetry={() => fetch("/api/users")} />; }
""",
            "src/retry.tsx": """export function Retry({ onRetry }) { return <button onClick={onRetry}>x</button>; }
""",
            "src/other.tsx": """import { createRoot } from "react-dom/client";
import { Retry } from "./retry";
createRoot(document.body).render(<Retry onRetry={() => fetch("/api/users/1")} />);
"""})
        self.assertEqual(found, {"src/main.tsx": ["GET /api/users"], "src/other.tsx": ["GET /api/users/{id}"]})

    def test_lists_put_together(self):
        self.assertEqual(self.pages({
            "src/main.tsx": START,
            "src/App.tsx": """const FIRST = [{ id: 1, show: () => fetch("/api/users") }];
const ALL = [...FIRST, { id: 2, show: () => fetch("/api/users/2") }];
export default function App() { ALL.find((one) => one.id === 1).show(); }
"""}), {"src/main.tsx": ["GET /api/users", "GET /api/users/{id}"]})

    def test_requirements_and_command_line(self):
        self.pages({"src/main.tsx": START, "src/App.tsx": """export default function App() {
  fetch("/api/users");
}
"""})
        mark(self.data, {"server/index.ts": {3: "PRD-1"}}, {"PRD-1": {"name": "PRD-1", "title": "Users"}})
        by_url = {(r["method"], r["url"]): [(q["key"], q["changed"]) for q in r["requirements"]]
                  for r in self.data["routes"]}
        self.assertEqual(by_url["GET", "/api/users"], [("PRD-1", True)])
        self.assertEqual(by_url["页面", "src/main.tsx"], [("PRD-1", False)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["chain", "--repo", str(self.root), "--db", self.db, "--kind", "page", "--json",
                                   *(a for name in LANGUAGES for a in ("--language", name))]), 0)
        self.assertEqual([r["url"] for r in json.loads(out.getvalue())["routes"]], ["src/main.tsx"])


if __name__ == "__main__":
    unittest.main()
