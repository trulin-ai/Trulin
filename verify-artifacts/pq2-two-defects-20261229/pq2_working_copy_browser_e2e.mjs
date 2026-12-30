/**
 * PQ2-D3 — Real Chrome E2E verification for durable working-copy save, close, reopen, reload,
 * verified-view separation, v2 non-collision, and workspace isolation.
 * ZERO Playwright route mocking. Uses real built frontend/dist + real FastAPI + disposable PG 16.
 */

import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require('B:/Trulin/frontend/node_modules/@playwright/test');

const DIST_DIR = 'B:/Trulin/frontend/dist';
const API_URL = process.env.PQ2_API_URL || 'http://127.0.0.1:18003';
const OUT_DIR = process.env.PQ2_OUT_DIR || 'B:/Trulin/verify-artifacts/pq2-two-defects-20261229';
const SHOTS_DIR = path.join(OUT_DIR, 'screenshots');
fs.mkdirSync(SHOTS_DIR, { recursive: true });

const DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.json': 'application/json',
  '.mjs': 'application/javascript; charset=utf-8',
};

function startProxyFrontend(distDir, apiBase) {
  const apiUrl = new URL(apiBase);
  const server = http.createServer((req, res) => {
    const reqUrl = req.url || '/';
    if (reqUrl.startsWith('/v1/') || reqUrl === '/health' || reqUrl === '/ready') {
      const proxy = http.request({
        hostname: apiUrl.hostname,
        port: apiUrl.port,
        path: reqUrl,
        method: req.method,
        headers: { ...req.headers, host: apiUrl.host },
      }, (upstream) => {
        res.writeHead(upstream.statusCode || 502, upstream.headers);
        upstream.pipe(res);
      });
      proxy.on('error', (err) => {
        res.writeHead(502, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: err.message }));
      });
      req.pipe(proxy);
      return;
    }
    const cleanPath = reqUrl.split('?')[0];
    let filePath = path.join(distDir, cleanPath === '/' ? 'index.html' : cleanPath);
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      filePath = path.join(distDir, 'index.html');
    }
    const ext = path.extname(filePath).toLowerCase();
    res.setHeader('Content-Type', MIME[ext] || 'application/octet-stream');
    fs.createReadStream(filePath).pipe(res);
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve({ server, url: `http://127.0.0.1:${server.address().port}` }));
  });
}

async function api(baseUrl, method, p, body, token, headers = {}) {
  const res = await fetch(`${baseUrl}${p}`, {
    method,
    headers: {
      ...(body && !(body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
    body: body ? (body instanceof FormData ? body : JSON.stringify(body)) : undefined,
  });
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch {}
  return { status: res.status, json, text };
}

async function wait(ms) { return new Promise((r) => setTimeout(r, ms)); }

function sha256File(p) {
  return crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
}

async function run() {
  const { server, url: feUrl } = await startProxyFrontend(DIST_DIR, API_URL);
  const v1Path = process.env.PQ2_V1_DOCX;
  const v2Path = process.env.PQ2_V2_DOCX;
  const storageRoot = process.env.PQ2_STORAGE_ROOT;
  if (!fs.existsSync(v1Path) || !fs.existsSync(v2Path)) throw new Error('Missing DOCX fixtures');

  const ts = Date.now();
  const report = {
    started_at: new Date().toISOString(),
    frontend_url: feUrl,
    api_url: API_URL,
    requests: [],
    checks: {},
    http_5xx: [],
    page_errors: [],
    console_errors: [],
    unexpected_console_errors: [],
  };

  const reg = await api(API_URL, 'POST', '/v1/auth/register', {
    name: 'PQ2D3 Browser Admin',
    email: `pq2d3-br-${ts}@trulin-pq2.example`,
    password: 'Pq2d3StrongPass!2026',
    organization_name: 'PQ2D3 Browser Org',
  });
  const orgId = reg.json?.user?.organization_id;
  let token = reg.json?.access_token;
  let refresh = reg.json?.refresh_token;

  const wiz = await api(API_URL, 'POST', '/v1/organizations/setup-wizard', {
    organization_id: orgId,
    name: 'PQ2D3 Browser Org',
    seed_baseline_policies: false,
    initial_workspace: { name: 'WS1', domain: 'governance' },
  }, token, { 'X-Organization-Id': orgId });
  token = wiz.json?.access_token || token;
  refresh = wiz.json?.refresh_token || refresh;

  const wsList = await api(API_URL, 'GET', `/v1/organizations/${orgId}/workspaces`, null, token, { 'X-Organization-Id': orgId });
  let ws1 = (Array.isArray(wsList.json) ? wsList.json : wsList.json?.workspaces || [])[0]?.id;
  if (!ws1) {
    const created = await api(API_URL, 'POST', `/v1/organizations/${orgId}/workspaces`, { name: 'WS1', domain: 'governance' }, token, { 'X-Organization-Id': orgId });
    ws1 = created.json?.id;
  }
  const ws2Res = await api(API_URL, 'POST', `/v1/organizations/${orgId}/workspaces`, { name: 'WS2', domain: 'governance' }, token, { 'X-Organization-Id': orgId });
  const ws2 = ws2Res.json?.id;
  const hdr1 = { 'X-Organization-Id': orgId, 'X-Workspace-Id': ws1 };
  const hdr2 = { 'X-Organization-Id': orgId, 'X-Workspace-Id': ws2 };

  const f1 = (await api(API_URL, 'POST', '/v1/folders', { name: 'WC Policies' }, token, hdr1)).json?.id;
  const uploadDoc = async (fp, name) => {
    const fd = new FormData();
    fd.append('file', new Blob([fs.readFileSync(fp)], { type: DOCX_MIME }), name);
    fd.append('organization_id', orgId);
    fd.append('folder_id', f1);
    fd.append('document_type', 'policy');
    fd.append('external_id', `file://${name}`);
    fd.append('provider', 'mock');
    fd.append('use_mock', 'true');
    return api(API_URL, 'POST', '/v1/documents/upload-and-extract', fd, token, hdr1);
  };

  const up1 = await uploadDoc(v1Path, 'wc_policy.docx');
  const docId = up1.json?.document_id;
  let ingStatus = null;
  for (let i = 0; i < 40; i++) {
    await wait(400);
    ingStatus = (await api(API_URL, 'GET', `/v1/documents/${docId}/ingestion-status`, null, token, hdr1)).json?.status;
    if (['READY', 'FAILED', 'QUARANTINED'].includes(ingStatus)) break;
  }
  report.doc_id = docId;
  report.ingestion_status = ingStatus;

  const upOther = await uploadDoc(v2Path, 'other_policy.docx');
  const doc2Id = upOther.json?.document_id;
  for (let i = 0; i < 40; i++) {
    await wait(400);
    const stOther = (await api(API_URL, 'GET', `/v1/documents/${doc2Id}/ingestion-status`, null, token, hdr1)).json?.status;
    if (['READY', 'FAILED', 'QUARANTINED'].includes(stOther)) break;
  }
  report.doc2_id = doc2Id;

  const v1CanonFile = path.join(storageRoot, 'artifacts', 'canonical', docId, 'v1_canonical.json');
  const v1ShaBefore = fs.existsSync(v1CanonFile) ? sha256File(v1CanonFile) : null;
  report.v1_sha_before = v1ShaBefore;

  const browser = await chromium.launch({
    headless: true,
    executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  });
  try {
    const ctx = await browser.newContext({ viewport: { width: 1360, height: 880 } });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => report.page_errors.push(e.message));
    page.on('console', (m) => {
      if (m.type() === 'error') {
        const text = m.text();
        report.console_errors.push(text);
        const isExpectedDoc2Delete404 = text.includes('status of 404') && report.checks.doc2_deleted_status === 200;
        if (!isExpectedDoc2Delete404) {
          report.unexpected_console_errors.push(text);
        }
      }
    });
    page.on('response', async (res) => {
      const u = res.url();
      if (res.status() >= 500) report.http_5xx.push({ status: res.status(), url: u });
      if (u.includes(`/v1/documents/${docId}/structured`)) {
        report.requests.push({ method: res.request().method(), url: u.replace(feUrl, ''), status: res.status() });
      }
    });

    await page.goto(feUrl, { waitUntil: 'domcontentloaded' });
    await page.evaluate(({ t, rt }) => {
      localStorage.setItem('ctl_token', t);
      if (rt) localStorage.setItem('ctl_refresh_token', rt);
    }, { t: token, rt: refresh });
    await page.reload({ waitUntil: 'networkidle' });
    await wait(1000);

    const openDocByName = async (fileName) => {
      await page.getByText('Documents', { exact: true }).first().click();
      await wait(800);
      await page.getByText('WC Policies', { exact: true }).first().click();
      await page.getByRole('button', { name: /Preview/i }).first().waitFor({ timeout: 10000 });
      const row = page.locator('tr', { hasText: fileName }).first();
      await row.getByRole('button', { name: /Preview/i }).click();
      await wait(1200);
    };

    const backToFolder = async () => {
      await page.getByText('Dashboard', { exact: true }).first().click();
      await wait(400);
      await page.getByText('Documents', { exact: true }).first().click();
      await wait(800);
      await page.getByText('WC Policies', { exact: true }).first().click();
      await page.getByRole('button', { name: /Preview/i }).first().waitFor({ timeout: 10000 });
    };

    const switchToDocInSidebar = async (labelRegex) => {
      const target = page.getByText(labelRegex).first();
      if (!(await target.isVisible().catch(() => false))) {
        await page.getByText('WC Policies', { exact: true }).first().click();
        await wait(500);
      }
      await page.getByText(labelRegex).first().click();
      await wait(1200);
    };

    // A. Open ingested doc containing verified original content.
    await openDocByName(/wc[_ ]policy/i);
    await page.getByTestId('document-edit-trigger').waitFor({ timeout: 10000 });
    await page.getByTestId('document-edit-trigger').click();
    await wait(500);
    const editorArea = page.locator('textarea').first();
    await editorArea.waitFor({ timeout: 10000 });
    const initialVal = await editorArea.inputValue();
    report.checks.initial_has_verified_original = initialVal.includes('VERIFIED_ORIGINAL_TEXT');

    // B + C + D + E. Edit, save working copy, retain working_copy_id, render immediately, show NOT-verified banner.
    await editorArea.fill('EDITED_WORKING_COPY_TEXT_V1: Draft hotel rate is $650 USD pending VP review.');
    await page.getByRole('button', { name: /Save Working Copy/i }).click();
    await page.waitForSelector('[data-testid="working-copy-banner"]', { timeout: 10000 });
    await wait(600);
    const savedBanner = await page.getByTestId('working-copy-banner').innerText();
    const savedCanvasText = await page.getByTestId('document-preview').innerText();
    const putReq = report.requests.find((r) => r.method === 'PUT' && r.status === 200);
    report.checks.banner_after_save = savedBanner;
    report.checks.saved_canvas_has_edit = savedCanvasText.includes('EDITED_WORKING_COPY_TEXT_V1');
    report.checks.put_working_copy_returned_200 = Boolean(putReq);
    report.checks.stored_hint_after_save = await page.evaluate(
      ({ o, w, d }) => localStorage.getItem(`trulin_wc_v1:${o}:${w}:${d}`),
      { o: orgId, w: ws1, d: docId },
    );
    await page.screenshot({ path: path.join(SHOTS_DIR, '01_working_copy_saved.png') });

    // F + G. Close and reopen same doc -> banner discovers saved working copy #1 -> click Resume!
    await backToFolder();
    await page.locator('tr', { hasText: /wc[_ ]policy/i }).first().getByRole('button', { name: /Preview/i }).click();
    await wait(1000);
    await page.waitForSelector('[data-testid="resume-working-copy-btn"]', { timeout: 10000 });
    await page.getByTestId('resume-working-copy-btn').click();
    await wait(800);
    const resumedCanvasText = await page.getByTestId('document-preview').innerText();
    report.checks.resumed_canvas_has_edit = resumedCanvasText.includes('EDITED_WORKING_COPY_TEXT_V1');
    await page.getByTestId('document-edit-trigger').click();
    await wait(500);
    const reopenedVal = await page.locator('textarea').first().inputValue();
    report.checks.reopened_value = reopenedVal;
    report.checks.reopened_has_edit = reopenedVal.includes('EDITED_WORKING_COPY_TEXT_V1');
    report.checks.explicit_get_working_copy = report.requests.some((r) => r.method === 'GET' && r.url.includes('working_copy=1') && r.status === 200);
    await page.screenshot({ path: path.join(SHOTS_DIR, '02_working_copy_resumed.png') });

    // H. Full browser reload -> reopen -> Resume working copy #1 still works!
    await page.reload({ waitUntil: 'networkidle' });
    await wait(1000);
    await openDocByName(/wc[_ ]policy/i);
    await page.waitForSelector('[data-testid="resume-working-copy-btn"]', { timeout: 10000 });
    await page.getByTestId('resume-working-copy-btn').click();
    await wait(800);
    await page.getByTestId('document-edit-trigger').click();
    await wait(500);
    const reloadVal = await page.locator('textarea').first().inputValue();
    report.checks.after_reload_has_edit = reloadVal.includes('EDITED_WORKING_COPY_TEXT_V1');
    await page.screenshot({ path: path.join(SHOTS_DIR, '03_after_reload_resumed.png') });

    // I. Switch to verified view and confirm original content remains unchanged.
    await page.getByTestId('view-verified-btn').click();
    await wait(800);
    const verifiedBanner = await page.getByTestId('working-copy-banner').innerText();
    report.checks.verified_banner_shows_verified = verifiedBanner.includes('Verified evidence');
    await page.getByTestId('document-edit-trigger').click();
    await wait(400);
    const verVal = await page.locator('textarea').first().inputValue();
    report.checks.verified_view_has_original_only = verVal.includes('VERIFIED_ORIGINAL_TEXT') && !verVal.includes('EDITED_WORKING_COPY_TEXT_V1');
    await page.screenshot({ path: path.join(SHOTS_DIR, '04_verified_view_restored.png') });

    // K1. Switch directly to second document (other_policy) in-place without unmounting -> no working-copy state leaks.
    await switchToDocInSidebar(/other[_ ]policy/i);
    report.checks.doc2_has_no_wc_banner = (await page.locator('[data-testid="working-copy-banner"]').count()) === 0;
    await page.getByTestId('document-edit-trigger').click();
    await wait(400);
    const doc2Val = await page.locator('textarea').first().inputValue();
    report.checks.doc2_no_leak = !doc2Val.includes('EDITED_WORKING_COPY_TEXT_V1') && doc2Val.includes('VERIFIED_V2_TEXT');

    // L1. Failed-save handling (real backend 404 after deleting doc2 while open — zero route mocking).
    const doc2PutStatuses = [];
    const onDoc2Put = (res) => {
      if (res.request().method() === 'PUT' && res.url().includes(`/v1/documents/${doc2Id}/structured`)) {
        doc2PutStatuses.push(res.status());
      }
    };
    page.on('response', onDoc2Put);
    const delDoc2 = await api(API_URL, 'DELETE', `/v1/documents/${doc2Id}?mode=permanent`, null, token, hdr1);
    report.checks.doc2_deleted_status = delDoc2.status;
    await page.locator('textarea').first().fill('SHOULD_NOT_SAVE_AFTER_DELETE');
    await page.getByRole('button', { name: /Save Working Copy/i }).click();
    const bannerEl = page.getByTestId('working-copy-banner');
    await bannerEl.waitFor({ state: 'visible', timeout: 10000 });
    const failBanner = await bannerEl.innerText();
    await page.screenshot({ path: path.join(SHOTS_DIR, '05_failed_save_404.png') });
    const doc2StoredHint = await page.evaluate(
      ({ o, w, d }) => localStorage.getItem(`trulin_wc_v1:${o}:${w}:${d}`),
      { o: orgId, w: ws1, d: doc2Id },
    );
    page.off('response', onDoc2Put);
    report.checks.doc2_put_statuses = doc2PutStatuses;
    report.checks.failed_save_banner = failBanner;
    report.checks.doc2_hint_not_stored = doc2StoredHint === null;
    report.checks.failed_save_honest = (
      doc2PutStatuses.includes(404)
      && failBanner.includes('Failed to save working copy (404)')
      && doc2StoredHint === null
    );

    // L2. Missing-copy hint handling in UI (stale localStorage hint #99 cleared with honest notice).
    await page.evaluate(
      ({ o, w, d }) => localStorage.setItem(`trulin_wc_v1:${o}:${w}:${d}`, '99'),
      { o: orgId, w: ws1, d: docId },
    );
    await backToFolder();
    await page.locator('tr', { hasText: /wc[_ ]policy/i }).first().getByRole('button', { name: /Preview/i }).click();
    await wait(1000);
    const missingBanner = await page.getByTestId('working-copy-banner').innerText();
    const clearedHint = await page.evaluate(
      ({ o, w, d }) => localStorage.getItem(`trulin_wc_v1:${o}:${w}:${d}`),
      { o: orgId, w: ws1, d: docId },
    );
    report.checks.missing_copy_banner = missingBanner;
    report.checks.missing_copy_cleared_hint = clearedHint === null && missingBanner.includes('#99 is no longer available');

    // J + M. Upload real v2 and confirm v1 verified hash unchanged + working copy #1 still discoverable!
    const up2 = await uploadDoc(v2Path, 'wc_policy.docx');
    for (let i = 0; i < 40; i++) {
      await wait(400);
      const st2 = (await api(API_URL, 'GET', `/v1/documents/${docId}/ingestion-status`, null, token, hdr1)).json?.status;
      if (['READY', 'FAILED', 'QUARANTINED'].includes(st2)) break;
    }
    const v1ShaAfter = fs.existsSync(v1CanonFile) ? sha256File(v1CanonFile) : null;
    report.v1_sha_after = v1ShaAfter;
    report.checks.v1_sha_unchanged = Boolean(v1ShaBefore && v1ShaBefore === v1ShaAfter);
    const structAfterV2 = await api(API_URL, 'GET', `/v1/documents/${docId}/structured`, null, token, hdr1);
    report.checks.v2_preserves_wc_list = JSON.stringify(structAfterV2.json?.available_working_copies) === '[1]';
    report.checks.v2_verified_version = structAfterV2.json?.verified_version_number;
    report.checks.missing_copy_404 = (await api(API_URL, 'GET', `/v1/documents/${docId}/structured?working_copy=99`, null, token, hdr1)).status === 404;

    // K2. Switch workspace to WS2 in UI & verify API isolation (WS2 sees 404).
    await page.getByText('WS1', { exact: true }).first().click();
    await wait(300);
    await page.getByText('WS2', { exact: true }).first().click();
    await wait(1200);
    const ws2BannerCount = await page.locator('[data-testid="working-copy-banner"]').count();
    const ws2BodyText = await page.locator('body').innerText();
    report.checks.ws2_ui_no_wc_leak = ws2BannerCount === 0 && !ws2BodyText.includes('EDITED_WORKING_COPY_TEXT_V1');
    report.checks.ws2_isolated_404 = (await api(API_URL, 'GET', `/v1/documents/${docId}/structured?working_copy=1`, null, token, hdr2)).status === 404;

    await ctx.close();
  } finally {
    await browser.close();
    server.close();
  }

  report.finished_at = new Date().toISOString();
  report.pass = (
    report.ingestion_status === 'READY'
    && report.checks.initial_has_verified_original
    && report.checks.put_working_copy_returned_200
    && report.checks.stored_hint_after_save === '1'
    && report.checks.saved_canvas_has_edit
    && report.checks.resumed_canvas_has_edit
    && report.checks.banner_after_save?.includes('NOT verified evidence')
    && report.checks.reopened_has_edit
    && report.checks.explicit_get_working_copy
    && report.checks.after_reload_has_edit
    && report.checks.verified_banner_shows_verified
    && report.checks.verified_view_has_original_only
    && report.checks.doc2_has_no_wc_banner
    && report.checks.doc2_no_leak
    && report.checks.doc2_deleted_status === 200
    && report.checks.failed_save_honest
    && report.checks.missing_copy_cleared_hint
    && report.checks.v1_sha_unchanged
    && report.checks.v2_preserves_wc_list
    && report.checks.missing_copy_404
    && report.checks.ws2_ui_no_wc_leak
    && report.checks.ws2_isolated_404
    && report.http_5xx.length === 0
    && report.page_errors.length === 0
    && report.unexpected_console_errors.length === 0
  );
  fs.writeFileSync(path.join(OUT_DIR, 'pq2_working_copy_browser_report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
  if (!report.pass) process.exit(1);
}

run().catch((e) => { console.error(e); process.exit(1); });

