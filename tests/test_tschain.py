"""From the endpoints of JavaScript and TypeScript servers to their tables."""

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

from reqkb import chain
from reqkb.atoms import Snapshot, build_snapshot
from reqkb.cli import main
from reqkb.interfaces import DYNAMIC

if HAS_PARSERS:
    from reqkb.tsroutes import Asked, joined, url_of


# A Node.js server around a worker: what start does happens once.
SERVER = """import { createServer } from "node:http";
import worker from "./w";
function makeHandler(d: { env: any }) {
  return async (req: any, res: any) => {
    const r = await worker.fetch(new Request("http://x" + req.url), d.env);
    res.end(await r.text());
  };
}
export async function start(db: any) {
  await db.prepare("INSERT INTO boot_log (id) VALUES (1)").run();
  const handler = makeHandler({ env: { DB: db } });
  createServer((q, s) => void handler(q, s)).listen(80);
}
start({});
"""


@unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
class Paths(unittest.TestCase):
    def test_regular_expressions(self):
        for regex, expected in (
                (r"/^\/a\/([^/]+)\/b$/", "/a/{param}/b"), (r"/^\/a\/(\d+)\/?$/i", "/a/{param}"),
                (r"/^\/v[0-9]+\/x$/", "/v{param}/x"), (r"/^\/files\/(.+)$/", "/files/{path:*}"),
                (r"/^\/(?:[a-f0-9]{8})$/", "/{param}")):
            with self.subTest(regex):
                self.assertEqual(url_of(regex), [Asked(url=expected)])
        for regex, expected in (
                (r"/^\/a(?:\/(\d+)(?:\/(x|y))?)?$/", ["/a/{param}/{param}", "/a/{param}", "/a"]),
                (r"/^\/a\/(\w+)(\/.*)?$/", ["/a/{param}", "/a/{param}/{path:*}"])):
            with self.subTest(regex):
                self.assertEqual(url_of(regex), [Asked(url=url) for url in expected])
        self.assertEqual(url_of(r"/^\/a\/b/"), [Asked(prefix="/a/b")])
        self.assertIsNone(url_of(r"/a|b/"))

    def test_joining(self):
        for parts, expected in ((("/api/", "/users/:id"), "/api/users/{id}"), (("", "/"), "/"),
                                (("/api", "/*"), "/api/{path:path}"), (("/a/:x{[0-9]+}", ""), "/a/{x}")):
            self.assertEqual(joined(*parts), expected)
            self.assertEqual(joined(joined(*parts)), expected)


@unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
class Chains(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        self.repo = Repo(self.root)
        self.db = str(Path(tmp.name) / "index.sqlite")

    def chains(self, files: dict[str, str]) -> dict[str, dict[str, str]]:
        """Method and path -> tables, with r, w or s and "?" if unsure."""
        self.repo.commit("x", files)
        build_snapshot(str(self.root), self.db, languages=LANGUAGES)
        with Snapshot(self.db) as snapshot:
            self.data = chain.build_chains(snapshot)
        return {f"{r['method']} {r['url']}": {
            name: "".join(sorted(h[0] for h in t["how"])) + ("" if t["sure"] else "?")
            for name, t in chain.tables_of(self.data, r).items()} for r in self.data["routes"]}

    def steps(self, start: str) -> set[str]:
        """The functions certainly on the way from an endpoint."""
        route = next(r for r in self.data["routes"] if f"{r['method']} {r['url']}" == start)
        return {self.data["steps"][at]["name"] for at, way in chain.reach(self.data, route).items()
                if way.sure}

    def test_a_worker_comparing_paths(self):
        found = self.chains({
            "wrangler.toml": 'main = "src/index.ts"\n[triggers]\ncrons = ["0 3 * * *"]\n',
            "src/index.ts":
                "import { handleAdmin } from './admin';\nimport { kind } from './kind';\n"
                "import { list, purge, type Deps } from './store';\n"
                "function build(env: Env): Deps { return { list: () => list(env) }; }\n"
                "export default {\n"
                "  async fetch(request: Request, env: Env) {\n"
                "    const url = new URL(request.url);\n"
                "    if (url.pathname === '/health') return new Response('ok');\n"
                "    const deps = build(env);\n"
                "    await seen(env);\n"
                "    if (kind(url.pathname) === 'admin') return handleAdmin(request, env, url, deps);\n"
                "    if (request.method === 'POST' && (url.pathname === '/a' || url.pathname === '/b')) {\n"
                "      return Response.json(await env.DB.prepare('INSERT INTO notes (x) VALUES (?)').run());\n"
                "    }\n"
                "    return new Response('no', { status: 404 });\n"
                "  },\n"
                "  async scheduled(event: unknown, env: Env) { await purge(env); },\n};\n"
                "async function seen(env: Env) { await env.DB.prepare('UPDATE visits SET n = n + 1').run(); }\n",
            "src/kind.ts":
                "export function kind(path: string) {\n  if (path.startsWith('/api/admin/')) return 'admin';\n"
                "  return 'page';\n}\n",
            "src/admin.ts":
                "import type { Deps } from './store';\nimport { rename } from './store';\n"
                "const PREFIX = '/api/admin/items/';\n"
                "export async function handleAdmin(req: Request, env: Env, url: URL, deps: Deps) {\n"
                "  if (url.pathname === '/api/admin/items' && req.method === 'GET') {\n"
                "    return Response.json(await deps.list());\n  }\n"
                "  const one = url.pathname.match(/^\\/api\\/admin\\/items\\/(\\d+)\\/log$/);\n"
                "  if (one) {\n    if (req.method !== 'GET') return new Response('', { status: 405 });\n"
                "    return Response.json(await env.DB.prepare(`SELECT * FROM log_${one[1]}`).all());\n  }\n"
                "  if (url.pathname.startsWith(PREFIX) && req.method === 'PUT') {\n"
                "    return put(env, url.pathname.slice(PREFIX.length));\n  }\n"
                "  return new Response('', { status: 404 });\n}\n"
                "async function put(env: Env, rest: string) {\n"
                "  if (rest === 'all') return Response.json(await env.DB.prepare('DELETE FROM items').run());\n"
                "  return Response.json(await rename(env, rest));\n}\n",
            "src/store.ts":
                "export interface Deps { list(): Promise<unknown> }\n"
                "const COLUMNS = 'id, name';\n"
                "export const list = (env: Env) => env.DB.prepare(`SELECT ${COLUMNS} FROM items`).all();\n"
                "export const rename = (env: Env, id: string) =>\n"
                "  env.DB.prepare('UPDATE items SET name = ?').bind(id).run();\n"
                "export async function purge(env: Env) { await env.DB.batch([\n"
                "  env.DB.prepare('DELETE FROM items'), env.DB.prepare('DELETE FROM notes')]); }\n"})
        self.assertEqual(found, {
            "ANY /health": {},
            "POST /a": {"notes": "w", "visits": "w"}, "POST /b": {"notes": "w", "visits": "w"},
            "GET /api/admin/items": {"items": "r", "visits": "w"},
            "GET /api/admin/items/{param}/log": {DYNAMIC: "r", "visits": "w"},
            "PUT /api/admin/items/{path:*}": {"items": "w", "visits": "w"},
            "PUT /api/admin/items/all": {"items": "w", "visits": "w"},
            "定时 src/index.ts:scheduled": {"items": "w", "notes": "w"}})
        self.assertEqual(self.data["routes"][0]["trigger"], "0 3 * * *")
        # Neither the other branches nor what they call are ahead of it.
        self.assertEqual(self.steps("POST /a"), {"default.fetch", "build", "seen"})
        self.assertEqual(self.data["unclear"], [])

    def test_a_name_used_again(self):
        """Each condition looks at what the name stands for there."""
        found = self.chains({"src/index.ts":
            "function pick(path: string) {\n"
            "  if (!path.startsWith('/c/')) return null;\n"
            "  return path.length > 9 ? null : { id: path.slice(3) };\n}\n"
            "async function api(request: Request, env: Env, path: string) {\n"
            "  if (request.method === 'GET' || OPEN.has(path)) return routes(request, env, path);\n"
            "  return await guarded(env, () => routes(request, env, path));\n}\n"
            "const OPEN = new Set(['/open']);\n"
            "async function routes(request: Request, env: Env, path: string) {\n"
            "  let m = path.match(/^\\/a\\/(\\w+)$/);\n"
            "  if (m && request.method === 'PUT') return run(env, 'UPDATE a SET x = 1');\n"
            "  m = path.match(/^\\/b\\/(\\w+)$/);\n"
            "  if (m) {\n"
            "    if (request.method === 'PUT') return run(env, 'UPDATE b SET x = 1');\n  }\n"
            "  if (odd(path)) {\n"
            "    if (request.method === 'PUT') return run(env, 'UPDATE c SET x = 1');\n  }\n"
            "  return new Response(pick(path) ? 'c' : 'none');\n}\n"
            "const run = async (env: Env, sql: string) => Response.json(await env.DB.prepare(sql).run());\n"
            "export default { async fetch(request: Request, env: Env) {\n"
            "  return api(request, env, new URL(request.url).pathname);\n} };\n"})
        self.assertEqual(found, {"PUT /a/{param}": {"a": "w"}, "PUT /b/{param}": {"b": "w"}})

    def test_other_frameworks_and_libraries(self):
        found = self.chains({
            "package.json": '{"name": "x"}',
            "koa.js":
                "const Koa = require('koa');\nconst Router = require('@koa/router');\n"
                "const knex = require('knex')({ client: 'pg' });\n"
                "const app = new Koa();\nconst router = new Router({ prefix: '/koa' });\n"
                "router.get('/users/:id', async (ctx) => { ctx.body = await knex('users').where({ id: 1 }).first(); });\n"
                "router.post('/users', async (ctx) => { await knex('users').insert(ctx.request.body); });\n"
                "app.use(router.routes());\n"
                "const more = new Router();\nmore.prefix('/more');\n"
                "more.get('/x', async (ctx) => { ctx.body = await knex('xs').select(); });\n"
                "app.use(more.routes());\n",
            "fastify.ts":
                "import Fastify from 'fastify';\nimport mongoose from 'mongoose';\n"
                "const Cat = mongoose.model('Cat', new mongoose.Schema({ name: String }));\n"
                "const app = Fastify();\n"
                "async function cats(instance) {\n"
                "  instance.get('/', async () => Cat.find({}));\n"
                "  instance.route({ method: 'DELETE', url: '/:id', handler: async (r) => Cat.deleteOne({ _id: r.params.id }) });\n}\n"
                "app.register(cats, { prefix: '/cats' });\n",
            "itty.ts":
                "import { Router } from 'itty-router';\nimport { createClient } from '@supabase/supabase-js';\n"
                "const db = createClient('a', 'b');\nconst router = Router({ base: '/itty' });\n"
                "router.get('/notes', async () => db.from('notes').select('*'));\n"
                "router.post('/notes', async (r) => db.from('notes').insert(await r.json()));\n"
                "export default { fetch: router.fetch };\n",
            "jobs.ts":
                "import cron from 'node-cron';\nimport { Worker } from 'bullmq';\n"
                "import { Kysely } from 'kysely';\nconst db = new Kysely<any>({});\n"
                "const clean = async () => { await db.deleteFrom('logs').execute(); };\n"
                "cron.schedule('0 4 * * *', clean);\n"
                "new Worker('mail', async (job) => { await db.selectFrom('mails').selectAll().execute(); });\n"})
        self.assertEqual({k: v for k, v in found.items() if k.split()[0].isupper() and k.isascii()}, {
            "GET /koa/users/{id}": {"users": "r"}, "POST /koa/users": {"users": "w"},
            "GET /more/x": {"xs": "r"},
            "GET /cats": {"cats": "r"}, "DELETE /cats/{id}": {"cats": "w"},
            "GET /itty/notes": {"notes": "r"}, "POST /itty/notes": {"notes": "w"}})
        self.assertEqual({(r["kind"], r["trigger"]): {*chain.tables_of(self.data, r)}
                          for r in self.data["routes"] if r["kind"] != "http"},
                         {("schedule", "0 4 * * *"): {"logs"}, ("task", "队列 mail"): {"mails"}})

    def test_a_named_part_of_a_query_is_no_table(self):
        found = self.chains({"w.ts":
            "import { Hono } from 'hono';\nimport { Kysely } from 'kysely';\n"
            "const db = new Kysely<any>({});\nconst app = new Hono();\n"
            "app.get('/a', async (c) => c.json(await db\n"
            "  .with('recent', (q) => q.selectFrom('posts').selectAll())\n"
            "  .with((cte) => cte('kept').materialized(), (q) => q.selectFrom('posts').selectAll())\n"
            "  .withRecursive('tree(id)', (q) => q.selectFrom('tags').selectAll())\n"
            "  .with('users', (q) => q.updateTable('users').set({ seen: 1 }).returningAll())\n"
            "  .selectFrom('recent').innerJoin('tree', 'tree.id', 'recent.id').crossJoin('users').leftJoin('kept', 'kept.id', 'tree.id').execute()));\n"
            "export default app;\n"})
        self.assertEqual(set(found["GET /a"]), {"posts", "tags", "users"})

    def test_sql_put_together_from_parts_names_its_parts(self):
        found = self.chains({"w.ts":
            "import { Hono } from 'hono';\nconst app = new Hono<{ Bindings: Env }>();\n"
            "const visits = (all: string) => all ? 'with visits as (select * from events)' : 'WITH visits AS (' + all + ')';\n"
            "app.get('/a', async (c) => c.json(await c.env.DB.prepare(\n"
            "  `${visits(c.req.query('all'))} select * from visits join pages on true`).all()));\n"
            "app.get('/b', async (c) => c.json(await c.env.DB.prepare('select * from visits').all()));\n"
            "app.get('/c', async (c) => c.json(await c.env.DB.prepare('update visits set n = n + 1').run()));\n"
            "export default app;\n"})
        self.assertNotIn("visits", found["GET /a"])
        self.assertEqual((found["GET /b"], found["GET /c"]), ({"visits": "r"}, {"visits": "w"}))
        self.assertIn("pages", found["GET /a"])

    def test_a_label_is_no_sql(self):
        found = self.chains({"w.ts":
            "import { Hono } from 'hono';\nconst app = new Hono<{ Bindings: Env }>();\n"
            "const t = (key: string, text: string) => text;\n"
            "app.get('/a', async (c) => { await c.env.DB.prepare('UPDATE posts SET seen = 1').run();\n"
            "  return c.text(t('update', 'Update your settings')); });\nexport default app;\n"})
        self.assertEqual(found["GET /a"], {"posts": "w"})

    def test_a_path_taken_apart(self):
        found = self.chains({"w.ts":
            "const under = (path: string, prefix: string) => path === prefix || path.startsWith(prefix + '/');\n"
            "export default { async fetch(req: Request, env: Env) {\n"
            "  const url = new URL(req.url);\n"
            "  if (under(url.pathname, '/old')) return env.DB.prepare('DELETE FROM old').run();\n"
            "  if (!under(url.pathname, '/api')) return new Response('');\n"
            "  const [kind, id, ...more] = url.pathname.slice('/api'.length).split('/').filter(Boolean);\n"
            "  if (kind === 'docs' && more.length === 0) {\n"
            "    if (id === undefined && req.method === 'GET') return env.DB.prepare('SELECT * FROM docs').all();\n"
            "    if (id !== undefined && req.method === 'PUT') return env.DB.prepare('UPDATE docs SET a = 1').run();\n"
            "  }\n"
            "  const parts = url.pathname.split('/');\n"
            "  if (parts[2] === 'tags' && parts.length === 3) return env.DB.prepare('SELECT * FROM tags').all();\n"
            "  return new Response('');\n} };\n"})
        self.assertEqual({k: v for k, v in found.items() if k != "ANY /old/{path:*}"}, {
            "ANY /old": {"old": "w"}, "GET /api/docs": {"docs": "r"}, "PUT /api/docs/{param}": {"docs": "w"},
            "ANY /api/tags": {"tags": "r"}})

    def test_functions_that_answer_or_leave_it_to_others(self):
        """``const a = await notes(...); if (a) return a;`` hands an answer on."""
        found = self.chains({
            "package.json": '{"name": "x"}',
            "server.ts": SERVER,
            "w.ts":
                "import { notes, logReader, type Deps } from './parts';\n"
                "const q = (env: any, sql: string) => env.DB.prepare(sql).all();\n"
                "async function route(req: Request, env: any, deps: Deps): Promise<Response> {\n"
                "  const url = new URL(req.url);\n"
                "  const a = await notes(req, url, env, deps); if (a) return a;\n"
                "  const b = await users(req, env);\n  if (b !== null) return b;\n"
                "  if (await plain({}, url.pathname, env)) return new Response('');\n"
                "  if (url.pathname === '/api/logs' && req.method === 'GET') {\n"
                "    return Response.json(deps.logs ? await deps.logs(5) : []);\n  }\n"
                "  if (url.pathname.startsWith('/api/more/')) { const d = await more(url.pathname, env); if (d) return d; }\n"
                "  return Response.json({}, { status: 404 });\n}\n"
                "async function users(req: Request, env: any) {\n"
                "  if (new URL(req.url).pathname !== '/api/users' || req.method !== 'GET') return null;\n"
                "  return json(await q(env, 'SELECT * FROM users'));\n}\n"
                "async function plain(res: any, path: string, env: any) {\n"
                "  if (path === '/plain') { res.end(await q(env, 'SELECT * FROM plain')); return true; }\n"
                "  return false;\n}\n"
                "async function more(path: string, env: any) {\n  const rest = path.slice('/api/more'.length);\n"
                "  const x = await deeper(rest, env); if (x) return x;\n"
                "  if (rest === '/one') return json(await q(env, 'SELECT * FROM one'));\n  return null;\n}\n"
                "async function deeper(rest: string, env: any): Promise<Response | null> {\n"
                "  if (rest === '/deep/a') return json(await q(env, 'SELECT * FROM deep'));\n  return null;\n}\n"
                "const json = (x: any) => new Response(JSON.stringify(x));\n"
                "const make = (env: any): Deps => ({ logs: logReader(env.DB) });\n"
                "const worker = { async fetch(req: Request, env: any): Promise<Response> {\n"
                "  return route(req, env, make(env));\n} };\nexport default worker;\n",
            "parts.ts":
                "export type Deps = { logs?: (n: number) => Promise<unknown> };\n"
                "export function logReader(db: any): (n: number) => Promise<unknown> {\n"
                "  return async (n) => db.prepare('SELECT id FROM logs LIMIT ?').bind(n).all();\n}\n"
                "export async function notes(req: Request, url: URL, env: any, deps: Deps): Promise<Response | null> {\n"
                "  if (url.pathname === '/api/notes' && req.method === 'GET') {\n"
                "    return Response.json(await env.DB.prepare('SELECT * FROM notes').all());\n  }\n"
                "  return null;\n}\n"})
        # The start of the server, that writes boot_log, is part of none.
        self.assertEqual(found, {
            "GET /api/notes": {"notes": "r"}, "GET /api/users": {"users": "r"}, "ANY /plain": {"plain": "r"},
            "GET /api/logs": {"logs": "r"}, "ANY /api/more/one": {"one": "r"}, "ANY /api/more/deep/a": {"deep": "r"}})

    def test_what_is_ahead_of_a_function_handed_over(self):
        found = self.chains({"w.ts":
            "const q = (env: any, sql: string) => env.DB.prepare(sql).all();\n"
            "async function guard(env: any, run: any) {\n  await q(env, 'SELECT * FROM locks');\n"
            "  return await scope(() => run(1));\n}\n"
            "function scope(f: any) { return f(); }\n"
            "async function job(env: any) {\n  await q(env, 'DELETE FROM old');\n"
            "  return guard(env, () => q(env, 'SELECT 1 FROM job'));\n}\n"
            "export default { async fetch(req: Request, env: any) {\n"
            "  const path = new URL(req.url).pathname;\n"
            "  if (path === '/job') return job(env);\n"
            "  await q(env, 'SELECT * FROM sessions');\n"
            "  return guard(env, async () => {\n"
            "    if (path === '/g') return Response.json(await q(env, 'SELECT * FROM g'));\n"
            "    return new Response('', { status: 404 });\n  });\n} };\n"})
        self.assertEqual(found["ANY /g"], {"g": "r", "sessions": "r", "locks": "r"})

    def test_a_wrapper_that_calls_itself(self):
        found = self.chains({"w.ts":
            "function retry(run: any): any {\n  try {\n    return run();\n  } catch {\n"
            "    return retry(() => run());\n  }\n}\n"
            "function again(run: any): any {\n  return again(() => run);\n}\n"
            "export default { async fetch(req: Request, env: any) {\n"
            "  const path = new URL(req.url).pathname;\n"
            "  await env.DB.prepare('SELECT * FROM sessions').all();\n"
            "  again(async () => { if (path === '/b') return new Response('b'); });\n"
            "  return retry(async () => {\n"
            "    if (path === '/a') return Response.json(await env.DB.prepare('SELECT * FROM a').all());\n"
            "    return new Response('', { status: 404 });\n  });\n} };\n"})
        self.assertEqual(found["ANY /a"], {"a": "r", "sessions": "r"})

    def test_parts_an_expression_takes_out(self):
        found = self.chains({"w.ts":
            "export default { async fetch(req: Request, env: any) {\n"
            "  const q = (sql: string) => env.DB.prepare(sql).all();\n"
            "  const path = new URL(req.url).pathname;\n"
            "  const m = path.match(/^\\/spaces(?:\\/([^/]+)(?:\\/(open|people))?)?$/);\n"
            "  if (m) {\n    const id = m[1];\n    const sub = m![2];\n"
            "    if (!id && req.method === 'GET') return Response.json(await q('SELECT * FROM spaces'));\n"
            "    if (id && !sub && req.method === 'DELETE') return Response.json(await q('DELETE FROM spaces'));\n"
            "    if (sub === 'people') {\n"
            "      if (req.method === 'GET') return Response.json(await q('SELECT * FROM people'));\n    }\n"
            "    return new Response('', { status: 405 });\n  }\n"
            "  const book = path.match(/^\\/api(?:\\/v2)?\\/book\\/([^/]+)\\/(.+)$/);\n"
            "  if (book) {\n    const what = book[2];\n"
            "    if (what === 'list' || what.startsWith('one/')) {\n"
            "      if (!(await q('SELECT * FROM users'))) return new Response('', { status: 404 });\n    }\n"
            "    if (what === 'list') return Response.json(await q('SELECT * FROM parts'));\n"
            "    if (what.startsWith('one/')) {\n\n\n"
            "      return Response.json(await q('SELECT * FROM part'));\n    }\n  }\n"
            "  return new Response('', { status: 404 });\n} };\n"})
        books = {f"ANY /api{v}/book/{{param}}/{end}": {table: "r", "users": "r"} for v in ("", "/v2")
                 for end, table in (("list", "parts"), ("one/{path:*}", "part"))}
        self.assertEqual({k: v for k, v in found.items() if k in books}, books)
        self.assertEqual({k: v for k, v in found.items() if "spaces" in k and not k.startswith("ANY")}, {
            "GET /spaces": {"spaces": "r"}, "DELETE /spaces/{param}": {"spaces": "w"},
            "GET /spaces/{param}/people": {"people": "r"}})

    def test_a_part_handed_to_another_function(self):
        found = self.chains({"w.ts": """async function inner(req: Request, s: any, path: string, noteId: string | null) {
  const tree = path.match(/^\\/api\\/folders\\/([\\w-]+)\\/tree$/);
  if (!tree && !noteId) return null;
  if (noteId) {
    if (req.method !== "PUT") return null;
    await s.move();
    return Response.json({ ok: true });
  }
  if (req.method !== "GET") return null;
  return Response.json(await s.list());
}
async function outer(req: Request, s: any): Promise<Response | null> {
  const path = new URL(req.url).pathname;
  const isFolders = path === "/api/folders" || path.startsWith("/api/folders/");
  const noteFolder = path.match(/^\\/api\\/notes\\/([0-9a-f-]+)\\/folder$/);
  if (!isFolders && !noteFolder) return null;
  const r = await inner(req, s, path, noteFolder?.[1] ?? null);
  if (r) return r;
  if (path === "/api/folders" && req.method === "GET") return Response.json(await s.list());
  return null;
}
export default { async fetch(req: Request, env: any) {
  const s = {
    move: () => env.DB.prepare("UPDATE folders SET n = 1").run(),
    list: () => env.DB.prepare("SELECT * FROM notes").all(),
  };
  const a = await outer(req, s);
  if (a) return a;
  return new Response("", { status: 404 });
} };
"""})
        self.assertEqual(found, {"GET /api/folders": {"notes": "r"}, "GET /api/folders/{param}/tree": {"notes": "r"},
                                 "PUT /api/notes/{param}/folder": {"folders": "w"}})

    def test_a_group_with_words_and_what_only_some_paths_reach(self):
        found = self.chains({"w.ts": """async function seen(req: Request, env: any, path: string, viewer: any) {
  const id = path.match(/^\\/api\\/notes\\/([0-9a-f-]+)\\/plan/)?.[1] ?? null;
  if (!id) return viewer;
  await env.DB.prepare("SELECT * FROM plans").all();
  return viewer;
}
export default { async fetch(req: Request, env: any) {
  const path = new URL(req.url).pathname;
  await seen(req, env, path, {});
  if (path === "/api/notes") return Response.json(await env.DB.prepare("SELECT * FROM notes").all());
  const m = path.match(/^\\/api\\/notes\\/([0-9a-f-]+)\\/tags(\\/history)?$/);
  if (m && !m[2] && req.method === "PUT") return Response.json(await env.DB.prepare("DELETE FROM tags").run());
  if (m && m[2] && req.method === "GET") return Response.json(await env.DB.prepare("SELECT * FROM log").all());
  const kind = path.match(/^\\/api\\/kinds\\/(\\w+)$/);
  if (kind) {
    if (kind[1] === "big") await env.DB.prepare("SELECT * FROM big").all();
    return Response.json(await env.DB.prepare("SELECT * FROM kinds").all());
  }
  if (m && m[2] === "/history" && req.method === "POST") return Response.json(await env.DB.prepare("DELETE FROM log").run());
  const plan = path.match(/^\\/api\\/notes\\/([0-9a-f-]+)\\/plan$/);
  if (plan) return Response.json(await env.DB.prepare("SELECT * FROM notes").all());
  return new Response("", { status: 404 });
} };
"""})
        self.assertEqual(found, {
            "ANY /api/kinds/{param}": {"kinds": "r", "big": "r"},  # nothing else would show that table
            "ANY /api/notes": {"notes": "r"}, "PUT /api/notes/{param}/tags": {"tags": "w"},
            "GET /api/notes/{param}/tags/history": {"log": "r"}, "POST /api/notes/{param}/tags/history": {"log": "w"},
            "ANY /api/notes/{param}/plan": {"notes": "r", "plans": "r"}})

    def test_what_runs_again_and_again(self):
        found = self.chains({"server.ts": """import { createServer } from "node:http";
function startSync(db: any) {
  setInterval(async () => { await db.prepare("UPDATE sync_state SET at = ?").bind(1).run(); }, 60000);
  setInterval(() => console.log("up"), 1000);
}
export function start(db: any) {
  startSync(db);
  createServer(async (req, res) => {
    const path = req.url;
    if (path === "/live") {
      setInterval(async () => { await db.prepare("SELECT * FROM events").all(); }, 5000);
      res.end("");
    }
  }).listen(80);
}
"""})
        self.assertEqual(found, {"ANY /live": {"events": "r"}, "定时 startSync.（匿名函数）": {"sync_state": "w"}})
        self.assertEqual([r["trigger"] for r in self.data["routes"] if r["kind"] == "schedule"], ["每 1 分钟"])

    def test_a_list_of_routes(self):
        found = self.chains({"w.ts":
            "const get = (env: Env) => env.DB.prepare('SELECT * FROM a').all();\n"
            "const routes = [\n  { method: 'GET', path: '/a', handler: get },\n"
            "  { method: 'POST', match: (p: string) => p.match(/^\\/a\\/([^/]+)$/),\n"
            "    handler: (env: Env) => env.DB.prepare('INSERT INTO a VALUES (1)').run() },\n];\n"
            "export default { async fetch(req: Request, env: Env) {\n"
            "  const path = new URL(req.url).pathname.replace(/^\\/v1/, '');\n"
            "  const route = routes.find((r) => r.method === req.method && (r.path === path || r.match(path)));\n"
            "  return route ? route.handler(env) : new Response('');\n} };\n"})
        self.assertEqual(found, {"GET /v1/a": {"a": "r"}, "POST /v1/a/{param}": {"a": "w"}})

    def test_a_node_server(self):
        found = self.chains({"server.js":
            "const http = require('node:http');\nconst { Pool } = require('pg');\nconst pool = new Pool();\n"
            "const jobs = { list: () => pool.query('SELECT * FROM jobs') };\n"
            "http.createServer(async (req, res) => {\n  const path = req.url.split('?')[0];\n"
            "  switch (path) {\n    case '/jobs':\n      if (req.method === 'POST') {\n"
            "        await pool.query({ text: 'INSERT INTO jobs VALUES (1)' });\n        res.end();\n        return;\n"
            "      }\n      res.end(JSON.stringify(await jobs.list()));\n      break;\n"
            "    case '/up':\n      res.end('ok');\n  }\n}).listen(80);\n"})
        self.assertEqual(found["POST /jobs"], {"jobs": "rw"} if "r" in found["POST /jobs"]["jobs"] else {"jobs": "w"})
        self.assertEqual(found["ANY /up"], {})

    def test_hono_and_drizzle(self):
        found = self.chains({
            "schema.ts": "import { pgTable, text } from 'drizzle-orm/pg-core';\n"
                         "export const users = pgTable('app_users', { id: text('id') });\n"
                         "export const posts = pgTable('posts', { id: text('id') });\n",
            "users.ts": "import { Hono } from 'hono';\nimport { drizzle } from 'drizzle-orm/d1';\n"
                        "import { sql } from 'drizzle-orm';\nimport { posts, users } from './schema';\n"
                        "import { guard } from './guard';\nconst app = new Hono<{}>();\n"
                        "app.get('/:id', guard, async (c) => {\n  const db = drizzle(c.env.DB);\n"
                        "  return c.json(await db.select().from(users).leftJoin(posts, true));\n});\n"
                        "app.on(['PUT', 'PATCH'], '/:id', (c) => { const db = drizzle(c.env.DB);\n"
                        "  return db.update(users).set({}); });\n"
                        "app.delete('/', (c) => drizzle(c.env.DB).run(sql`DELETE FROM ${posts} WHERE 1`));\n"
                        "app.get('/x/query', (c) => drizzle(c.env.DB).query.posts.findMany({ with: { users: true } }));\n"
                        "export default app;\n",
            "guard.ts": "export const guard = async (c: any, next: any) => {\n"
                        "  await c.env.DB.prepare('SELECT * FROM sessions').first(); await next(); };\n",
            "index.ts": "import { Hono } from 'hono';\nimport users from './users';\n"
                        "const app = new Hono().basePath('/api');\napp.route('/users', users);\n"
                        "app.get('/', (c) => c.text('x')).all('/any', (c) => c.text('y'));\nexport default app;\n"})
        self.assertEqual(found, {
            "GET /api/users/{id}": {"app_users": "r", "posts": "r", "sessions": "r"},
            "PUT /api/users/{id}": {"app_users": "w"}, "PATCH /api/users/{id}": {"app_users": "w"},
            "DELETE /api/users": {"posts": "w"},
            "GET /api/users/x/query": {"app_users": "r", "posts": "r"},
            "GET /api": {}, "ANY /api/any": {}})

    def test_express_and_prisma(self):
        found = self.chains({
            "prisma/schema.prisma": "model User {\n  id Int @id\n  posts Post[]\n}\n"
                                    "model Post {\n  id Int @id\n  user User @relation\n  @@map(\"posts\")\n}\n",
            "db.ts": "import { PrismaClient } from '@prisma/client';\nexport const prisma = new PrismaClient();\n",
            "wrap.ts": "export const wrap = (fn: any) => async (req: any, res: any, next: any) => {\n"
                       "  try { await fn(req, res); } catch (e) { next(e); } };\n",
            "routes.ts": "import { Router } from 'express';\nimport { prisma } from './db';\n"
                         "import { wrap } from './wrap';\nimport * as users from './users';\n"
                         "const router = Router();\nrouter.route('/users').get(wrap(users.list)).post(users.add);\n"
                         "router.delete('/users/:id', wrap(async (req: any) => {\n"
                         "  await prisma.$transaction(async (tx) => { await tx.post.deleteMany({}); });\n"
                         "  await prisma.$queryRaw`SELECT 1 FROM audit`;\n}));\nexport { router };\n",
            "users.ts": "import { prisma } from './db';\n"
                        "export const list = () => prisma.user.findMany({ include: { posts: true } });\n"
                        "export const add = () => prisma.user.create({ data: { posts: { create: [{}] } } });\n",
            "app.ts": "import express from 'express';\nimport { router } from './routes';\n"
                      "const app = express();\napp.use(express.json());\napp.use('/api', router);\n"
                      "app.get('/ping', (_req, res) => { res.send('ok'); });\napp.listen(1);\n"
                      "const lost = express.Router();\nlost.get('/lost', (_req, res) => res.end());\n"})
        self.assertEqual(found, {
            "GET /api/users": {"User": "r", "posts": "r"}, "POST /api/users": {"User": "w", "posts": "w"},
            "DELETE /api/users/{id}": {"posts": "w", "audit": "r"}, "GET /ping": {}, "GET /lost": {}})
        self.assertEqual([r["url"] for r in self.data["routes"] if r["unknown"]], ["/lost"])
        self.assertEqual(self.data["tables"]["posts"]["path"], "prisma/schema.prisma")

    def test_nest_and_typeorm(self):
        found = self.chains({
            "main.ts": "import { NestFactory } from '@nestjs/core';\n"
                       "async function start() { const app = await NestFactory.create({}); app.setGlobalPrefix('v1'); }\n",
            "cat.entity.ts": "import { Entity, ManyToOne } from 'typeorm';\n@Entity()\nexport class CatToy { id: number; }\n"
                             "@Entity('cats')\nexport class Cat {\n  @ManyToOne(() => CatToy)\n  toy: CatToy;\n}\n",
            "guard.ts": "export class Guard { canActivate() { return true; } }\n",
            "cats.ts": "import { Body, Controller, Get, Post, UseGuards } from '@nestjs/common';\n"
                       "import { Cron } from '@nestjs/schedule';\n"
                       "import { InjectRepository } from '@nestjs/typeorm';\nimport { Repository } from 'typeorm';\n"
                       "import { Cat } from './cat.entity';\nimport { Guard } from './guard';\n"
                       "export interface Store { all(): unknown }\n"
                       "export class CatStore implements Store {\n"
                       "  constructor(@InjectRepository(Cat) private readonly cats: Repository<Cat>) {}\n"
                       "  all() { return this.cats.find({ relations: ['toy'] }); }\n"
                       "  add() { return this.cats.save({}); }\n"
                       "  @Cron('0 0 * * *')\n  clean() { return this.cats.createQueryBuilder().delete().execute(); }\n}\n"
                       "@Controller('cats')\n@UseGuards(Guard)\nexport class Cats {\n"
                       "  constructor(private store: CatStore, private other: Store) {}\n"
                       "  @Get(':id')\n  one() { return this.other.all(); }\n"
                       "  @Post()\n  add(@Body() body: any) { return this.store.add(); }\n}\n"})
        self.assertEqual(found, {
            "GET /v1/cats/{id}": {"cats": "r", "cat_toy": "r"}, "POST /v1/cats": {"cats": "w"},
            "定时 CatStore.clean": {"cats": "rw"} if "r" in found["定时 CatStore.clean"]["cats"] else {"cats": "w"}})
        self.assertIn("Guard.canActivate", self.steps("POST /v1/cats"))

    def test_next(self):
        found = self.chains({
            "app/(shop)/api/items/[id]/route.ts":
                "import { q } from '@/lib/db';\nexport async function GET() { return q('SELECT * FROM items'); }\n"
                "export const POST = async () => { q('INSERT INTO items VALUES (1)'); };\n",
            "package.json": "{}", "lib/db.ts": "import postgres from 'postgres';\nconst sql = postgres();\n"
                                               "export const q = (text: string) => sql.unsafe(text);\n",
            "pages/api/old/[...rest].js":
                "import { q } from '@/lib/db';\nexport default async function handler(req, res) {\n"
                "  if (req.method === 'POST') { await q('DELETE FROM old'); return res.end(); }\n"
                "  if (req.method === 'GET') { res.json(await q('SELECT * FROM old')); }\n}\n"})
        self.assertEqual(found, {
            "GET /api/items/{id}": {"items": "r"}, "POST /api/items/{id}": {"items": "w"},
            "POST /api/old/{rest:path}": {"old": "w"}, "GET /api/old/{rest:path}": {"old": "r"}})

    def test_a_function_only_kept_and_parts_from_elsewhere(self):
        found = self.chains({
            "parts.ts": "const a = 1, b = 2, c = 3, d = 4, e = [a, b, c, d], f = [e, e, e, e, e, e, e];\n"
                        "export const parts = ['SELECT *', 'FROM kept'];\n",
            "w.ts":
                "import { parts } from './parts';\n"
                "const waiting: any[] = [];\n"
                "function keep(f: any) { waiting.push(f); }\n"
                "function through(f: any) { keep(f); }\n"
                "function start(f: any) { return f(); }\n"
                "function begin(f: any) { return start(f); }\n"
                "export default { async fetch(req: Request, env: any) {\n"
                "  const path = new URL(req.url).pathname;\n"
                "  function drop() { return env.DB.prepare('DELETE FROM dropped').run(); }\n"
                "  if (path === '/keep') { keep(drop); through(drop); return new Response(''); }\n"
                "  if (path === '/run') { return begin(drop); }\n"
                "  if (path === '/parts') { return env.DB.prepare(parts.join(' ')).all(); }\n"
                "  return new Response('');\n} };\n"})
        self.assertEqual(found, {"ANY /keep": {"dropped": "w?"}, "ANY /run": {"dropped": "w"}, "ANY /parts": {"kept": "r"}})

    def test_one_of_several(self):
        found = self.chains({"w.ts":
            "interface Store { get(): unknown }\n"
            "class One implements Store { constructor(private db: any) {}\n"
            "  get() { return this.db.prepare('SELECT * FROM one').all(); } }\n"
            "class Two implements Store { constructor(private db: any) {}\n"
            "  get() { return this.db.prepare('SELECT * FROM two').all(); } }\n"
            "function pick(env: any): Store { return env.X ? new One(env.DB) : new Two(env.DB); }\n"
            "export default { async fetch(req: Request, env: any) {\n"
            "  if (new URL(req.url).pathname === '/x') { return Response.json(await pick(env).get()); }\n"
            "  return new Response('');\n} };\n"})
        self.assertEqual(found, {"ANY /x": {"one": "r?", "two": "r?"}})

    def test_objects_that_stand_for_each_other(self):
        found = self.chains({"src/w.ts":
            "const one = { a: (env: any) => env.DB.prepare('SELECT * FROM one').all() };\n"
            "const two = { b: (env: any) => env.DB.prepare('SELECT * FROM two').all() };\n"
            "function first(it: typeof one, env: any) { return it.b(env); }\n"
            "function second(it: typeof two, env: any) { return it.none(env); }\n"
            "export default { async fetch(req: Request, env: any) {\n"
            "  if (new URL(req.url).pathname === '/x') { second(one, env); return first(two, env); }\n"
            "  return new Response('');\n} };\n"})
        self.assertEqual(found, {"ANY /x": {"two": "r"}})

    def test_with_python_and_the_commands(self):
        self.repo.commit("REQ-1 both", {
            "app.py": "from flask import Flask\nimport sqlite3\napp = Flask(__name__)\n\n\n@app.get('/py')\ndef py():\n"
                      "    return sqlite3.connect('x').execute('SELECT * FROM shared').fetchall()\n",
            "reqkb.json": json.dumps({"languages": list(LANGUAGES), "capabilities": [], "requirements": {}}),
            "src/server.ts": "import { Hono } from 'hono';\nconst app = new Hono();\n"
                             "app.get('/ts/:id', (c) => c.env.DB.prepare('SELECT * FROM shared').all());\n"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["chain", "shared", "--repo", str(self.root)])
        self.assertIn("GET /py", out.getvalue())
        self.assertIn("GET /ts/{id}", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["chain", "GET /ts/3", "--repo", str(self.root)])
        self.assertIn("读表 shared（第 3 行）", out.getvalue())
        self.assertIn("REQ-1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
