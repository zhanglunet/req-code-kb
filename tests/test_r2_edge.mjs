import assert from 'node:assert/strict';
import test from 'node:test';

import { onRequest as onGraph } from '../functions/graph/[[path]].js';
import { onRequest as onWiki } from '../functions/wiki/[[path]].js';
import { isSafeArtifactKey, isSafeSegment, mergeWikiManifests } from '../site/r2_edge.js';

function makeBucket(map) {
  const reads = [];
  return {
    reads,
    async get(key) {
      reads.push(key);
      if (!(key in map)) return null;
      const entry = map[key];
      const text = typeof entry.body === 'string' ? entry.body : JSON.stringify(entry.body);
      return {
        body: text,
        httpEtag: entry.etag || '"etag-1"',
        async text() { return text; },
        async json() { return JSON.parse(text); },
      };
    },
  };
}

function makeCtx(url, { path = [], bucket = null, method = 'GET', headers = {}, nextBody = 'STATIC', nextStatus = 200 } = {}) {
  let nextCalled = 0;
  const ctx = {
    request: new Request(url, { method, headers }),
    env: bucket ? { WIKI_R2: bucket } : {},
    params: { path },
    async next() {
      nextCalled++;
      const ct = url.endsWith('.json') ? 'application/json; charset=utf-8' : 'text/plain; charset=utf-8';
      return new Response(nextBody, { status: nextStatus, headers: { 'Content-Type': ct } });
    },
  };
  return { ctx, getNextCalled: () => nextCalled };
}

function sampleBucket() {
  const pointer = {
    project: 'demo',
    repo_slug: 'acme/demo',
    commit: 'abc1234567',
    artifacts: {
      wiki_html: 'repos/acme/demo/abc1234567/index.html',
      wiki_json: 'repos/acme/demo/abc1234567/wiki.json',
      llms_txt: 'repos/acme/demo/abc1234567/llms.txt',
      graph: 'repos/acme/demo/abc1234567/graph.json',
    },
  };
  return makeBucket({
    'projects/demo.json': { body: pointer },
    'repos/acme/demo/latest.json': { body: pointer },
    'repos/acme/demo/abc1234567/index.html': { body: '<h1>demo wiki</h1>', etag: '"html-v1"' },
    'repos/acme/demo/abc1234567/wiki.json': { body: { project: 'demo', source: 'llm' }, etag: '"wiki-v1"' },
    'repos/acme/demo/abc1234567/llms.txt': { body: '# demo llms', etag: '"llms-v1"' },
    'repos/acme/demo/abc1234567/graph.json': { body: { name: 'demo' }, etag: '"graph-v1"' },
    'wiki-manifest.json': {
      body: {
        generated: '2026-12-31 12:00 CST',
        base_url: 'https://req-code-kb.pages.dev',
        count: 2,
        projects: [
          { project: 'demo', source: 'llm', repo_slug: 'acme/demo', commit: 'abc1234567' },
          { project: 'alpha', source: 'curated', repo_slug: 'org/alpha', commit: '1111111' },
        ],
      },
    },
  });
}

test('safety helpers reject traversal and non-repo keys', () => {
  assert.equal(isSafeSegment('healthchecks'), true);
  assert.equal(isSafeSegment('Django-CRM'), true);
  assert.equal(isSafeSegment('..'), false);
  assert.equal(isSafeSegment('.'), false);
  assert.equal(isSafeSegment('a/b'), false);
  assert.equal(isSafeSegment(''), false);

  assert.equal(isSafeArtifactKey('repos/acme/demo/abc/index.html'), true);
  assert.equal(isSafeArtifactKey('secrets/key.json'), false);
  assert.equal(isSafeArtifactKey('repos/../secret.json'), false);
  assert.equal(isSafeArtifactKey('repos/acme//demo/index.html'), false);
});

test('unbound WIKI_R2 and portal root pass through to next()', async () => {
  const unbound = makeCtx('https://example.com/wiki/demo/index.html', { path: ['demo', 'index.html'] });
  const r1 = await onWiki(unbound.ctx);
  assert.equal(await r1.text(), 'STATIC');
  assert.equal(unbound.getNextCalled(), 1);

  const root = makeCtx('https://example.com/wiki/', { path: [], bucket: sampleBucket() });
  const r2 = await onWiki(root.ctx);
  assert.equal(await r2.text(), 'STATIC');
  assert.equal(root.getNextCalled(), 1);

  const portal = makeCtx('https://example.com/wiki/index.html', { path: ['index.html'], bucket: sampleBucket() });
  const r3 = await onWiki(portal.ctx);
  assert.equal(await r3.text(), 'STATIC');
  assert.equal(portal.getNextCalled(), 1);

  const graphIndex = makeCtx('https://example.com/graph/index.json', { path: ['index.json'], bucket: sampleBucket() });
  const r4 = await onGraph(graphIndex.ctx);
  assert.equal(await r4.text(), 'STATIC');
  assert.equal(graphIndex.getNextCalled(), 1);
});

test('manifest.json merges static and R2 manifests with curated-first ordering', async () => {
  const staticManifest = JSON.stringify({
    generated: '2026-12-30 10:00 CST',
    base_url: 'https://req-code-kb.pages.dev',
    count: 2,
    projects: [
      { project: 'demo', source: 'draft', repo_slug: 'acme/demo', commit: 'old' },
      { project: 'beta', source: 'draft', repo_slug: 'org/beta', commit: '2222222' },
    ],
  });
  const mergedDirect = mergeWikiManifests(JSON.parse(staticManifest), {
    generated: '2026-12-31 12:00 CST',
    projects: [{ project: 'demo', source: 'llm' }],
  });
  assert.equal(mergedDirect.count, 2);
  assert.equal(mergedDirect.projects[0].project, 'demo');
  assert.equal(mergedDirect.projects[0].source, 'llm');

  const req = makeCtx('https://example.com/wiki/manifest.json', {
    path: ['manifest.json'],
    bucket: sampleBucket(),
    nextBody: staticManifest,
  });
  const resp = await onWiki(req.ctx);
  assert.equal(resp.status, 200);
  assert.equal(resp.headers.get('X-Reqkb-Source'), 'r2-merged');
  const body = await resp.json();
  assert.equal(body.count, 3);
  assert.deepEqual(body.projects.map((p) => p.project), ['alpha', 'demo', 'beta']);
  assert.equal(body.projects[1].source, 'llm');
});

test('project wiki routes serve from R2 with redirect, ETag 304, and HEAD support', async () => {
  const bucket = sampleBucket();

  const noSlash = makeCtx('https://example.com/wiki/demo', { path: ['demo'], bucket });
  const rRedir = await onWiki(noSlash.ctx);
  assert.equal(rRedir.status, 302);
  assert.equal(rRedir.headers.get('Location'), '/wiki/demo/');

  const withSlash = makeCtx('https://example.com/wiki/demo/', { path: ['demo'], bucket });
  const rHtml = await onWiki(withSlash.ctx);
  assert.equal(rHtml.status, 200);
  assert.equal(rHtml.headers.get('X-Reqkb-Source'), 'r2');
  assert.equal(rHtml.headers.get('X-Reqkb-Commit'), 'abc1234567');
  assert.equal(rHtml.headers.get('ETag'), '"html-v1"');
  assert.equal(await rHtml.text(), '<h1>demo wiki</h1>');

  const notMod = makeCtx('https://example.com/wiki/demo/index.html', {
    path: ['demo', 'index.html'],
    bucket,
    headers: { 'If-None-Match': '"html-v1"' },
  });
  const r304 = await onWiki(notMod.ctx);
  assert.equal(r304.status, 304);
  assert.equal(await r304.text(), '');

  const head = makeCtx('https://example.com/wiki/demo/llms.txt', {
    path: ['demo', 'llms.txt'],
    bucket,
    method: 'HEAD',
  });
  const rHead = await onWiki(head.ctx);
  assert.equal(rHead.status, 200);
  assert.equal(rHead.headers.get('Content-Type'), 'text/plain; charset=utf-8');
  assert.equal(await rHead.text(), '');

  const wikiJson = makeCtx('https://example.com/wiki/demo/wiki.json', { path: ['demo', 'wiki.json'], bucket });
  const rJson = await onWiki(wikiJson.ctx);
  assert.equal(rJson.status, 200);
  assert.deepEqual(await rJson.json(), { project: 'demo', source: 'llm' });
});

test('owner/repo routes redirect HTML and stream raw artifacts from R2', async () => {
  const bucket = sampleBucket();

  const repoRoot = makeCtx('https://example.com/wiki/acme/demo', { path: ['acme', 'demo'], bucket });
  const r1 = await onWiki(repoRoot.ctx);
  assert.equal(r1.status, 302);
  assert.equal(r1.headers.get('Location'), '/wiki/demo/index.html');

  const repoHtml = makeCtx('https://example.com/wiki/acme/demo/index.html', {
    path: ['acme', 'demo', 'index.html'],
    bucket,
  });
  const r2 = await onWiki(repoHtml.ctx);
  assert.equal(r2.status, 302);
  assert.equal(r2.headers.get('Location'), '/wiki/demo/index.html');

  const repoLlms = makeCtx('https://example.com/wiki/acme/demo/llms.txt', {
    path: ['acme', 'demo', 'llms.txt'],
    bucket,
  });
  const r3 = await onWiki(repoLlms.ctx);
  assert.equal(r3.status, 200);
  assert.equal(await r3.text(), '# demo llms');

  const repoGraph = makeCtx('https://example.com/wiki/acme/demo/graph.json', {
    path: ['acme', 'demo', 'graph.json'],
    bucket,
  });
  const r4 = await onWiki(repoGraph.ctx);
  assert.equal(r4.status, 200);
  assert.deepEqual(await r4.json(), { name: 'demo' });
});

test('graph route serves R2 project JSON and missing/tampered keys fall back safely', async () => {
  const bucket = sampleBucket();
  const ok = makeCtx('https://example.com/graph/demo.json', { path: ['demo.json'], bucket });
  const r1 = await onGraph(ok.ctx);
  assert.equal(r1.status, 200);
  assert.equal(r1.headers.get('X-Reqkb-Source'), 'r2');
  assert.equal(r1.headers.get('X-Reqkb-Commit'), 'abc1234567');
  assert.deepEqual(await r1.json(), { name: 'demo' });

  const missing = makeCtx('https://example.com/wiki/unknown/', { path: ['unknown'], bucket });
  const r2 = await onWiki(missing.ctx);
  assert.equal(await r2.text(), 'STATIC');
  assert.equal(missing.getNextCalled(), 1);

  const tamperedBucket = makeBucket({
    'projects/evil.json': {
      body: {
        project: 'evil',
        commit: 'deadbeef',
        artifacts: { wiki_html: 'secrets/token.txt', graph: 'repos/../secret.json' },
      },
    },
    'secrets/token.txt': { body: 'TOP_SECRET' },
  });
  const evilWiki = makeCtx('https://example.com/wiki/evil/', { path: ['evil'], bucket: tamperedBucket });
  const r3 = await onWiki(evilWiki.ctx);
  assert.equal(await r3.text(), 'STATIC');
  assert.equal(evilWiki.getNextCalled(), 1);
  assert.ok(!tamperedBucket.reads.includes('secrets/token.txt'));

  const evilGraph = makeCtx('https://example.com/graph/evil.json', { path: ['evil.json'], bucket: tamperedBucket });
  const r4 = await onGraph(evilGraph.ctx);
  assert.equal(await r4.text(), 'STATIC');
  assert.equal(evilGraph.getNextCalled(), 1);
  assert.ok(!tamperedBucket.reads.includes('repos/../secret.json'));

  const traversal = makeCtx('https://example.com/wiki/../secret', { path: ['..', 'secret'], bucket: tamperedBucket });
  const r5 = await onWiki(traversal.ctx);
  assert.equal(await r5.text(), 'STATIC');
  assert.equal(traversal.getNextCalled(), 1);
});
