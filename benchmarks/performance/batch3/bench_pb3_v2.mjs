/**
 * PB3 Corrected Paired Chrome Benchmark (v2)
 *
 * Key fixes vs v1:
 * 1. ZERO Playwright `context.route(...)` interception so Chromium's HTTP cache
 *    (memory + disk) remains 100% enabled.
 * 2. Both static assets (Cache-Control: public, max-age=31536000, immutable, ETag, gzip)
 *    AND deterministic synthetic `/v1/*` API fixtures (Cache-Control: private, no-store)
 *    are served from the same-origin loopback Node HTTP server.
 * 3. External hosts are blocked offline via Chromium's `--host-resolver-rules`
 *    without disabling HTTP caching.
 * 4. CDP Network events + PerformanceResourceTiming record exact cache evidence
 *    (memory cache, disk cache, 304 revalidation, network transfer bytes).
 * 5. `doc_nav_ready_ms` measures real destination readiness (document title rendered
 *    and loading state cleared) — NO fixed 600 ms wait.
 * 6. `startup_longtask_blocking_ms` replaces mislabeled `tbt_ms` (explicitly
 *    documented as custom navigation-start -> app_ready long-task sum).
 */

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import zlib from 'node:zlib';
import crypto from 'node:crypto';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require('B:/Trulin/frontend/node_modules/@playwright/test');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.json': 'application/json',
  '.woff2': 'font/woff2',
};

function buildSyntheticFixtures() {
  const orgId = 'aaaaaaaa-0000-4000-8000-000000000001';
  const userId = 'aaaaaaaa-1111-4000-8000-000000000001';
  const wsId = 'ws-a1';
  const org = {
    id: orgId,
    name: 'PB3 Bench Org',
    slug: 'pb3-bench-org',
    status: 'active',
    setup_completed: true,
    workspaces: [{ id: wsId, name: 'General Workspace', domain: 'general' }],
    governance_config: { setup_completed: true, workspaces: [{ id: wsId, name: 'General Workspace' }] },
  };
  const user = {
    id: userId,
    organization_id: orgId,
    organization_name: org.name,
    email: 'pb3-bench@example.com',
    name: 'PB3 Bench Admin',
    role: 'admin',
    status: 'active',
    is_verified: true,
    active_workspace_id: wsId,
  };
  const folders = Array.from({ length: 4 }, (_, i) => ({
    id: `f1000000-0000-4000-8000-00000000000${i + 1}`,
    organization_id: orgId,
    workspace_id: wsId,
    parent_id: null,
    name: `Policy Folder ${i + 1}`,
    depth: 0,
    document_count: 12,
  }));
  const documents = Array.from({ length: 50 }, (_, i) => ({
    id: `d0000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
    organization_id: orgId,
    folder_id: folders[i % folders.length].id,
    title: `PB3 Policy Document ${i + 1}`,
    document_type: 'policy',
    status: 'active',
    version_number: 1,
    claim_count: 10,
    created_at: new Date(Date.UTC(2026, 11, 28, 12, 0, i)).toISOString(),
    updated_at: new Date(Date.UTC(2026, 11, 28, 12, 0, i)).toISOString(),
  }));
  const claims = Array.from({ length: 50 }, (_, i) => ({
    id: `c0000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
    organization_id: orgId,
    claim_text: `Automated refunds above $2,500 require supervisor review (rule ${i + 1}).`,
    subject: `Refund Policy ${i % 10}`,
    predicate: 'requires_review_above',
    object: '$2,500',
    status: i % 2 === 0 ? 'verified' : 'active',
    trust_score: 0.91,
    created_at: new Date(Date.UTC(2026, 11, 28, 12, 0, i)).toISOString(),
  }));
  return { orgId, userId, wsId, org, user, folders, documents, claims };
}

function makeFakeJwt(fx) {
  const b64 = (obj) => Buffer.from(JSON.stringify(obj)).toString('base64url');
  return `${b64({ alg: 'HS256', typ: 'JWT' })}.${b64({ sub: fx.userId, org_id: fx.orgId, role: 'admin', exp: 4102444800 })}.benchsig`;
}

function apiFixtureResponse(pathname, fx) {
  if (pathname === '/v1/auth/me') return fx.user;
  if (pathname === '/v1/auth/sso/providers') return { providers: [] };
  if (pathname === '/v1/auth/permissions/matrix') return { roles: {}, permissions: [] };
  if (pathname === '/v1/organizations/my-organizations') return [{ ...fx.org, is_current: true, role: 'admin', member_count: 1 }];
  if (pathname === '/v1/organizations/my-invitations') return [];
  if (pathname === '/v1/organizations') return [{ ...fx.org, member_count: 1 }];
  if (pathname === '/v1/organizations/my') return [{ ...fx.org, is_current: true, role: 'admin', member_count: 1 }];
  if (pathname === '/v1/organizations/invites/my') return [];
  if (/^\/v1\/organizations\/[^/]+\/workspaces$/.test(pathname)) return fx.org.workspaces;
  if (pathname.endsWith('/setup-status')) return { organization_id: fx.orgId, organization_name: fx.org.name, setup_completed: true, steps: {} };
  if (pathname === '/v1/auth/personas') return [];
  if (pathname === '/v1/chat/sessions') return [];
  if (pathname === '/v1/users') return [fx.user];
  if (pathname === '/v1/folders') return fx.folders;
  if (pathname === '/v1/documents') return fx.documents;
  if (pathname === '/v1/claims') return fx.claims;
  if (pathname === '/v1/claims/lifecycle-summary') return { total: 50, verified: 25, active: 25, candidate: 0, rejected: 0, superseded: 0 };
  if (pathname === '/v1/sources/catalog') return { connectors: [], categories: [] };
  if (pathname === '/v1/sources') return [];
  if (pathname === '/v1/conflicts/pending') return [];
  if (pathname === '/v1/conflicts/health') return { score: 96, active_claims: 50, pending_conflicts: 0 };
  if (pathname === '/v1/hitl/escalations') return [];
  if (pathname === '/v1/mcp/tokens') return [];
  if (pathname === '/v1/mcp/telemetry') return [];
  if (pathname === '/v1/audit/logs') return [];
  if (pathname === '/v1/audit/summary') return { total_evaluations: 10, permits: 8, blocks: 1, reviews: 1, prevented_liability_usd: 25000 };
  if (pathname === '/v1/steward/drift') return { drift_score: 0, decaying_claims: 0, alerts: [] };
  if (pathname === '/v1/monitoring/quality') return { quality_score: 96 };
  if (pathname === '/v1/health') return { status: 'ok' };
  return {};
}

function startUnifiedServer(distDir, fx) {
  const gzipCache = new Map();
  const etagCache = new Map();
  const requestCounts = { assets: 0, api: 0 };

  const server = http.createServer((req, res) => {
    const reqPath = (req.url || '/').split('?')[0];
    const acceptGzip = String(req.headers['accept-encoding'] || '').includes('gzip');

    // Same-origin deterministic synthetic API (no Playwright route interception!)
    if (reqPath.startsWith('/v1/')) {
      requestCounts.api += 1;
      const raw = Buffer.from(JSON.stringify(apiFixtureResponse(reqPath, fx)));
      res.setHeader('Content-Type', 'application/json; charset=utf-8');
      res.setHeader('Cache-Control', 'private, no-store');
      if (acceptGzip && raw.length >= 1024) {
        const gz = zlib.gzipSync(raw, { level: 6 });
        res.setHeader('Content-Encoding', 'gzip');
        res.setHeader('Content-Length', String(gz.length));
        res.end(gz);
      } else {
        res.setHeader('Content-Length', String(raw.length));
        res.end(raw);
      }
      return;
    }

    let filePath = path.join(distDir, reqPath === '/' ? 'index.html' : reqPath);
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      filePath = path.join(distDir, 'index.html');
    }
    const ext = path.extname(filePath).toLowerCase();
    const contentType = MIME[ext] || 'application/octet-stream';
    let raw = fs.readFileSync(filePath);
    // Strip external font/GIS tags identically for baseline & optimized so offline
    // runs never wait on external DNS while keeping Chromium HTTP caching 100% enabled.
    if (ext === '.html') {
      const html = raw
        .toString('utf8')
        .replace(/<link[^>]+fonts\.google[^>]*>/gi, '')
        .replace(/<link[^>]+fonts\.gstatic[^>]*>/gi, '')
        .replace(/<script[^>]+accounts\.google\.com[^>]*><\/script>/gi, '');
      raw = Buffer.from(html, 'utf8');
    }
    const compressible = ['.html', '.js', '.mjs', '.css', '.json', '.svg'].includes(ext);
    const isHashedAsset = filePath.includes(`${path.sep}assets${path.sep}`);

    let etag = etagCache.get(filePath);
    if (!etag) {
      etag = `"${crypto.createHash('sha1').update(raw).digest('hex').slice(0, 16)}"`;
      etagCache.set(filePath, etag);
    }
    res.setHeader('ETag', etag);
    res.setHeader('Cache-Control', isHashedAsset ? 'public, max-age=31536000, immutable' : 'no-cache');
    if (req.headers['if-none-match'] === etag) {
      res.writeHead(304);
      res.end();
      return;
    }

    if (isHashedAsset) requestCounts.assets += 1;
    res.setHeader('Content-Type', contentType);
    if (acceptGzip && compressible) {
      let gz = gzipCache.get(filePath);
      if (!gz) {
        gz = zlib.gzipSync(raw, { level: 6 });
        gzipCache.set(filePath, gz);
      }
      res.setHeader('Content-Encoding', 'gzip');
      res.setHeader('Content-Length', String(gz.length));
      res.end(gz);
    } else {
      res.setHeader('Content-Length', String(raw.length));
      res.end(raw);
    }
  });

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({ server, url: `http://127.0.0.1:${addr.port}`, requestCounts });
    });
  });
}

async function runLoad(page, cdp, distUrl, captureCache) {
  const cdpJs = new Map();
  const cdpResponses = [];
  const servedFromCacheIds = new Set();
  const onServedFromCache = (ev) => {
    servedFromCacheIds.add(ev.requestId);
  };
  const onResp = (ev) => {
    const u = ev.response.url;
    if (u.startsWith(distUrl) && u.endsWith('.js')) {
      cdpJs.set(ev.requestId, {
        name: new URL(u).pathname,
        status: ev.response.status,
        fromDiskCache: Boolean(ev.response.fromDiskCache),
        fromMemoryCache: servedFromCacheIds.has(ev.requestId),
        fromPrefetchCache: Boolean(ev.response.fromPrefetchCache),
        fromServiceWorker: Boolean(ev.response.fromServiceWorker),
        encodedDataLength: ev.response.encodedDataLength || 0,
        cacheControl: ev.response.headers?.['cache-control'] || ev.response.headers?.['Cache-Control'] || '',
      });
    }
  };
  const onFinished = (ev) => {
    const entry = cdpJs.get(ev.requestId);
    if (entry) {
      if (servedFromCacheIds.has(ev.requestId)) entry.fromMemoryCache = true;
      entry.encodedDataLength = entry.fromMemoryCache ? 0 : (ev.encodedDataLength || entry.encodedDataLength);
      cdpResponses.push(entry);
    }
  };
  if (captureCache) {
    cdp.on('Network.requestServedFromCache', onServedFromCache);
    cdp.on('Network.responseReceived', onResp);
    cdp.on('Network.loadingFinished', onFinished);
  }

  const t0 = Date.now();
  await page.goto(`${distUrl}/`, { waitUntil: 'load' });
  await page.waitForSelector('header.global-top-bar', { timeout: 15000 });
  await page.getByText('General Workspace', { exact: false }).first().waitFor({ state: 'visible', timeout: 10000 });
  await page.waitForTimeout(150);
  const appReadyMs = Date.now() - t0;

  // Measure resource timing & custom startup long-task blocking sum (NOT standard FCP->TTI TBT)
  const perf = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0];
    const js = performance.getEntriesByType('resource').filter((r) => r.name.endsWith('.js'));
    const sum = (arr, k) => arr.reduce((a, b) => a + (b[k] || 0), 0);
    return {
      dcl_ms: nav ? nav.domContentLoadedEventEnd : 0,
      load_ms: nav ? nav.loadEventEnd : 0,
      initial_js_count: js.length,
      initial_js_transfer_bytes: sum(js, 'transferSize'),
      initial_js_decoded_bytes: sum(js, 'decodedBodySize'),
      js_resources: js.map((r) => ({
        name: new URL(r.name).pathname,
        transferSize: r.transferSize || 0,
        encodedBodySize: r.encodedBodySize || 0,
        decodedBodySize: r.decodedBodySize || 0,
      })),
      lcp_ms: window.__pb3Perf?.lcp || 0,
      cls: window.__pb3Perf?.cls || 0,
      startup_longtask_blocking_ms: window.__pb3Perf?.startupLongTaskBlocking || 0,
      used_js_heap_mb: performance.memory ? performance.memory.usedJSHeapSize / (1024 * 1024) : 0,
    };
  });

  if (captureCache) {
    cdp.off('Network.requestServedFromCache', onServedFromCache);
    cdp.off('Network.responseReceived', onResp);
    cdp.off('Network.loadingFinished', onFinished);
  }

  // Classify each JS resource cache source from CDP + ResourceTiming
  let jsFromDiskCache = 0;
  let jsFromMemoryCache = 0;
  let jsFrom304 = 0;
  let jsFromNetwork = 0;
  let jsNetworkEncodedBytes = 0;
  for (const r of cdpResponses) {
    const rt = perf.js_resources.find((x) => x.name === r.name);
    if (r.fromDiskCache) {
      jsFromDiskCache += 1;
    } else if (r.fromMemoryCache || (rt && rt.transferSize === 0 && rt.decodedBodySize > 0)) {
      jsFromMemoryCache += 1;
    } else if (r.status === 304) {
      jsFrom304 += 1;
      jsNetworkEncodedBytes += r.encodedDataLength;
    } else {
      jsFromNetwork += 1;
      jsNetworkEncodedBytes += r.encodedDataLength;
    }
  }

  return {
    appReadyMs,
    perf,
    cacheEvidence: {
      cdp_js_entries: cdpResponses,
      js_from_disk_cache: jsFromDiskCache,
      js_from_memory_cache: jsFromMemoryCache,
      js_from_304: jsFrom304,
      js_from_network: jsFromNetwork,
      js_network_encoded_bytes: jsNetworkEncodedBytes,
    },
  };
}

async function measurePairMember(browser, srv, fx, fakeJwt, variant, pair, runOrder, cacheMode) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send('Network.enable');

  const pageErrors = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  await context.addInitScript(({ token, org, user, wsId }) => {
    try {
      localStorage.setItem('ctl_token', token);
      localStorage.setItem('context_layer_active_org_id', org.id);
      localStorage.setItem('context_layer_active_ws_id', wsId);
      localStorage.setItem('ctl_user', JSON.stringify(user));
    } catch {}
    window.__pb3Perf = { lcp: 0, cls: 0, startupLongTaskBlocking: 0 };
    try {
      new PerformanceObserver((list) => {
        for (const e of list.getEntries()) window.__pb3Perf.lcp = Math.max(window.__pb3Perf.lcp, e.startTime);
      }).observe({ type: 'largest-contentful-paint', buffered: true });
      new PerformanceObserver((list) => {
        for (const e of list.getEntries()) if (!e.hadRecentInput) window.__pb3Perf.cls += e.value;
      }).observe({ type: 'layout-shift', buffered: true });
      new PerformanceObserver((list) => {
        for (const e of list.getEntries()) window.__pb3Perf.startupLongTaskBlocking += Math.max(0, e.duration - 50);
      }).observe({ type: 'longtask', buffered: true });
    } catch {}
  }, { token: fakeJwt, org: fx.org, user: fx.user, wsId: fx.wsId });

  if (cacheMode === 'warm') {
    // Prime HTTP cache natively (zero route interception)
    await page.goto(`${srv.url}/`, { waitUntil: 'load' });
    await page.waitForSelector('header.global-top-bar', { timeout: 15000 });
    await page.getByText('General Workspace', { exact: false }).first().waitFor({ state: 'visible', timeout: 10000 });
    await page.waitForTimeout(150);
  }

  const serverAssetsBefore = srv.requestCounts.assets;
  const loaded = await runLoad(page, cdp, srv.url, true);
  const serverAssetRequestsDuringLoad = srv.requestCounts.assets - serverAssetsBefore;

  // FIX 3: Measure TRUE destination readiness on Documents navigation (NO fixed 600ms wait!)
  let docNavReadyMs = null;
  let docNavFailed = false;
  let docNavError = null;
  const navStart = performance.now();
  try {
    await page.locator('header.global-top-bar nav button', { hasText: 'Documents' }).click();
    // Wait until BOTH folder tree and document row from /v1/folders + /v1/documents are rendered
    // (destination ready, chunk loaded, initial loading state cleared — NO fixed 600ms wait!).
    await page.getByText('PB3 Policy Document 1', { exact: true }).first().waitFor({ state: 'visible', timeout: 10000 });
    docNavReadyMs = Number((performance.now() - navStart).toFixed(2));
  } catch (err) {
    docNavFailed = true;
    docNavError = err.message;
  }

  const docChunks = await page.evaluate(() => {
    const js = performance.getEntriesByType('resource').filter((r) => r.name.endsWith('.js'));
    return {
      names: js.map((r) => new URL(r.name).pathname),
      total_transfer_bytes: js.reduce((a, b) => a + (b.transferSize || 0), 0),
    };
  });

  await context.close();
  return {
    pair,
    run_order: runOrder,
    variant,
    cache_mode: cacheMode,
    app_ready_ms: loaded.appReadyMs,
    dcl_ms: Number(loaded.perf.dcl_ms.toFixed(2)),
    load_ms: Number(loaded.perf.load_ms.toFixed(2)),
    initial_js_count: loaded.perf.initial_js_count,
    initial_js_transfer_bytes: loaded.perf.initial_js_transfer_bytes,
    initial_js_decoded_bytes: loaded.perf.initial_js_decoded_bytes,
    lcp_ms: Number(loaded.perf.lcp_ms.toFixed(2)),
    cls: Number(loaded.perf.cls.toFixed(5)),
    startup_longtask_blocking_ms: Number(loaded.perf.startup_longtask_blocking_ms.toFixed(2)),
    used_js_heap_mb: Number(loaded.perf.used_js_heap_mb.toFixed(2)),
    server_asset_requests_during_load: serverAssetRequestsDuringLoad,
    js_from_disk_cache: loaded.cacheEvidence.js_from_disk_cache,
    js_from_memory_cache: loaded.cacheEvidence.js_from_memory_cache,
    js_from_304: loaded.cacheEvidence.js_from_304,
    js_from_network: loaded.cacheEvidence.js_from_network,
    js_network_encoded_bytes: loaded.cacheEvidence.js_network_encoded_bytes,
    cdp_js_entries: loaded.cacheEvidence.cdp_js_entries,
    doc_nav_ready_ms: docNavReadyMs,
    doc_nav_failed: docNavFailed,
    doc_nav_error: docNavError,
    doc_loaded_pdf_vendor: docChunks.names.some((n) => n.includes('pdf-vendor')),
    doc_loaded_docx_vendor: docChunks.names.some((n) => n.includes('docx-vendor')),
    page_errors: pageErrors.length,
    page_error_messages: pageErrors,
  };
}

async function main() {
  const baseDist = process.argv[2];
  const optDist = process.argv[3];
  const outJsonl = process.argv[4];
  const pairs = Number(process.argv[5] || 6);

  fs.mkdirSync(path.dirname(outJsonl), { recursive: true });
  if (fs.existsSync(outJsonl)) fs.unlinkSync(outJsonl);

  const fx = buildSyntheticFixtures();
  const fakeJwt = makeFakeJwt(fx);
  const srvBase = await startUnifiedServer(baseDist, fx);
  const srvOpt = await startUnifiedServer(optDist, fx);

  // Offline via host-resolver-rules (keeps HTTP cache 100% enabled; zero external requests!)
  const browser = await chromium.launch({
    channel: 'chrome',
    headless: true,
    args: ['--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE localhost'],
  });

  const fh = fs.openSync(outJsonl, 'a');
  let order = 0;
  try {
    for (let pair = 1; pair <= pairs; pair++) {
      const seq = pair % 2 === 1 ? ['baseline', 'optimized'] : ['optimized', 'baseline'];
      for (const cacheMode of ['cold', 'warm']) {
        for (const variant of seq) {
          order += 1;
          const srv = variant === 'baseline' ? srvBase : srvOpt;
          const rec = await measurePairMember(browser, srv, fx, fakeJwt, variant, pair, order, cacheMode);
          fs.writeSync(fh, `${JSON.stringify(rec)}\n`);
        }
      }
    }
    console.log(JSON.stringify({ ok: true, pairs, total_samples: order, browser_args: 'host-resolver-rules offline, zero route interception' }));
  } finally {
    fs.closeSync(fh);
    await browser.close();
    srvBase.server.closeAllConnections?.();
    srvOpt.server.closeAllConnections?.();
    srvBase.server.close();
    srvOpt.server.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
