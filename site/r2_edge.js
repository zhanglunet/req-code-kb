/* Edge R2 proxy helpers for Cloudflare Pages Functions (/wiki/* and /graph/*).
 * Pure ES module with zero external dependencies (runs in Workers and Node 20/22).
 */

const SAFE_SEGMENT = /^[A-Za-z0-9._-]+$/;
const SAFE_ARTIFACT_KEY = /^repos\/[A-Za-z0-9._/-]+$/;
const SOURCE_ORDER = { curated: 0, llm: 1, draft: 2 };
const MUTABLE_CACHE = 'public, max-age=300';
const PROJECT_LEAVES = {
  'index.html': ['wiki_html', 'text/html; charset=utf-8'],
  'llms.txt': ['llms_txt', 'text/plain; charset=utf-8'],
  'wiki.json': ['wiki_json', 'application/json; charset=utf-8'],
};
const REPO_LEAVES = {
  'llms.txt': ['llms_txt', 'text/plain; charset=utf-8'],
  'wiki.json': ['wiki_json', 'application/json; charset=utf-8'],
  'graph.json': ['graph', 'application/json; charset=utf-8'],
};

export function isSafeSegment(seg) {
  return (
    typeof seg === 'string'
    && seg.length > 0
    && seg !== '.'
    && seg !== '..'
    && SAFE_SEGMENT.test(seg)
  );
}

export function isSafeArtifactKey(key) {
  if (typeof key !== 'string' || !SAFE_ARTIFACT_KEY.test(key)) return false;
  if (key.includes('..') || key.includes('//')) return false;
  return true;
}

export function mergeWikiManifests(staticManifest, r2Manifest) {
  const byProject = new Map();
  if (staticManifest && Array.isArray(staticManifest.projects)) {
    for (const item of staticManifest.projects) {
      if (item && item.project) byProject.set(item.project, item);
    }
  }
  if (r2Manifest && Array.isArray(r2Manifest.projects)) {
    for (const item of r2Manifest.projects) {
      if (item && item.project) byProject.set(item.project, item);
    }
  }
  const projects = Array.from(byProject.values()).sort((a, b) => {
    const oa = SOURCE_ORDER[a.source] ?? 2;
    const ob = SOURCE_ORDER[b.source] ?? 2;
    if (oa !== ob) return oa - ob;
    return String(a.project).toLowerCase().localeCompare(String(b.project).toLowerCase());
  });
  const base = (r2Manifest && r2Manifest.base_url) || (staticManifest && staticManifest.base_url) || '';
  const genA = (staticManifest && staticManifest.generated) || '';
  const genB = (r2Manifest && r2Manifest.generated) || '';
  return {
    generated: genB >= genA ? genB : genA,
    base_url: base,
    count: projects.length,
    projects,
  };
}

function normalizeSegments(rawPath) {
  if (Array.isArray(rawPath)) {
    return rawPath.filter((p) => typeof p === 'string' && p.length > 0);
  }
  if (typeof rawPath === 'string' && rawPath.length > 0) {
    return rawPath.split('/').filter(Boolean);
  }
  return [];
}

function etagMatches(headerVal, etag) {
  if (!headerVal || !etag) return false;
  const norm = (s) => s.trim().replace(/^W\//, '');
  const target = norm(etag);
  return headerVal.split(',').some((part) => {
    const t = norm(part);
    return t === '*' || t === target;
  });
}

async function readJsonFromR2(bucket, key) {
  try {
    const obj = await bucket.get(key);
    if (!obj) return null;
    if (typeof obj.json === 'function') return await obj.json();
    const text = typeof obj.text === 'function' ? await obj.text() : await new Response(obj.body).text();
    return JSON.parse(text);
  } catch {
    return null;
  }
}

async function serveArtifact(bucket, key, { request, contentType, commit }) {
  if (!isSafeArtifactKey(key)) return null;
  const obj = await bucket.get(key);
  if (!obj) return null;

  const headers = new Headers();
  headers.set('Content-Type', contentType);
  headers.set('Cache-Control', MUTABLE_CACHE);
  headers.set('X-Content-Type-Options', 'nosniff');
  headers.set('X-Reqkb-Source', 'r2');
  if (commit) headers.set('X-Reqkb-Commit', String(commit));

  const etag = obj.httpEtag || obj.etag || '';
  if (etag) headers.set('ETag', etag);

  if (etag && etagMatches(request.headers.get('If-None-Match'), etag)) {
    return new Response(null, { status: 304, headers });
  }
  if (request.method === 'HEAD') {
    return new Response(null, { status: 200, headers });
  }
  return new Response(obj.body, { status: 200, headers });
}

function redirectTo(url, pathname) {
  const target = new URL(url.toString());
  target.pathname = pathname;
  target.search = '';
  return new Response(null, {
    status: 302,
    headers: {
      Location: target.pathname,
      'Cache-Control': MUTABLE_CACHE,
      'X-Content-Type-Options': 'nosniff',
    },
  });
}

export async function handleWikiRequest(context) {
  const { request, env, params, next } = context;
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return next();
  }
  const bucket = env && env.WIKI_R2;
  if (!bucket) {
    return next();
  }

  const segs = normalizeSegments(params && params.path);
  if (segs.length === 0 || (segs.length === 1 && segs[0] === 'index.html')) {
    return next();
  }

  if (segs.length === 1 && segs[0] === 'manifest.json') {
    const [r2Manifest, staticResp] = await Promise.all([
      readJsonFromR2(bucket, 'wiki-manifest.json'),
      next(),
    ]);
    if (!r2Manifest || !Array.isArray(r2Manifest.projects)) {
      return staticResp;
    }
    let staticManifest = null;
    if (staticResp && staticResp.ok) {
      try {
        staticManifest = await staticResp.json();
      } catch {
        staticManifest = null;
      }
    }
    const merged = mergeWikiManifests(staticManifest, r2Manifest);
    const headers = new Headers({
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': MUTABLE_CACHE,
      'X-Content-Type-Options': 'nosniff',
      'X-Reqkb-Source': 'r2-merged',
    });
    if (request.method === 'HEAD') {
      return new Response(null, { status: 200, headers });
    }
    return new Response(JSON.stringify(merged, null, 2) + '\n', { status: 200, headers });
  }

  const url = new URL(request.url);

  // /wiki/<project> or /wiki/<project>/
  if (segs.length === 1) {
    const project = segs[0];
    if (!isSafeSegment(project)) return next();
    const pointer = await readJsonFromR2(bucket, `projects/${project}.json`);
    if (!pointer || !pointer.artifacts) return next();
    if (!url.pathname.endsWith('/')) {
      return redirectTo(url, `/wiki/${encodeURIComponent(project)}/`);
    }
    const resp = await serveArtifact(bucket, pointer.artifacts.wiki_html, {
      request,
      contentType: 'text/html; charset=utf-8',
      commit: pointer.commit,
    });
    return resp || next();
  }

  // /wiki/<project>/<leaf> OR /wiki/<owner>/<repo>
  if (segs.length === 2) {
    const [first, second] = segs;
    if (!isSafeSegment(first) || !isSafeSegment(second)) return next();

    if (PROJECT_LEAVES[second]) {
      const pointer = await readJsonFromR2(bucket, `projects/${first}.json`);
      if (pointer && pointer.artifacts) {
        const [artKey, ctype] = PROJECT_LEAVES[second];
        const resp = await serveArtifact(bucket, pointer.artifacts[artKey], {
          request,
          contentType: ctype,
          commit: pointer.commit,
        });
        if (resp) return resp;
      }
    }

    const latest = await readJsonFromR2(bucket, `repos/${first}/${second}/latest.json`);
    if (latest && latest.project && isSafeSegment(latest.project)) {
      return redirectTo(url, `/wiki/${encodeURIComponent(latest.project)}/index.html`);
    }
    return next();
  }

  // /wiki/<owner>/<repo>/<leaf>
  if (segs.length === 3) {
    const [owner, repo, leaf] = segs;
    if (!isSafeSegment(owner) || !isSafeSegment(repo) || !isSafeSegment(leaf)) return next();
    const latest = await readJsonFromR2(bucket, `repos/${owner}/${repo}/latest.json`);
    if (!latest || !latest.artifacts) return next();
    if (leaf === 'index.html') {
      if (latest.project && isSafeSegment(latest.project)) {
        return redirectTo(url, `/wiki/${encodeURIComponent(latest.project)}/index.html`);
      }
      return next();
    }
    if (REPO_LEAVES[leaf]) {
      const [artKey, ctype] = REPO_LEAVES[leaf];
      const resp = await serveArtifact(bucket, latest.artifacts[artKey], {
        request,
        contentType: ctype,
        commit: latest.commit,
      });
      if (resp) return resp;
    }
    return next();
  }

  return next();
}

export async function handleGraphRequest(context) {
  const { request, env, params, next } = context;
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return next();
  }
  const bucket = env && env.WIKI_R2;
  if (!bucket) {
    return next();
  }
  const segs = normalizeSegments(params && params.path);
  if (segs.length !== 1 || !segs[0].endsWith('.json')) {
    return next();
  }
  const project = segs[0].slice(0, -5);
  if (project === 'index' || !isSafeSegment(project)) {
    return next();
  }
  const pointer = await readJsonFromR2(bucket, `projects/${project}.json`);
  if (!pointer || !pointer.artifacts) {
    return next();
  }
  const resp = await serveArtifact(bucket, pointer.artifacts.graph, {
    request,
    contentType: 'application/json; charset=utf-8',
    commit: pointer.commit,
  });
  return resp || next();
}
