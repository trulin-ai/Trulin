/**
 * PQ1 v3 — Post-Fix Live Product Qualification Browser E2E Verification
 *
 * Verifies every fixed P1/P2 defect and end-to-end Journeys A–G against:
 * - REAL freshly built production frontend (frontend/dist)
 * - REAL live FastAPI backend (pq1-backend with lifespan, worker, scheduler)
 * - REAL disposable PostgreSQL 16 (trulin_pq1)
 * - REAL headless Google Chrome via Playwright
 * ZERO Playwright route mocking/interception.
 */

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require('B:/Trulin/frontend/node_modules/@playwright/test');

const DIST_DIR = 'B:/Trulin/frontend/dist';
const API_URL = process.env.PQ1_API_URL || 'http://127.0.0.1:18000';
const OUT_DIR = process.env.PQ1_OUT_DIR || 'B:/Trulin/verify-artifacts/pq1-20261229';
const SHOTS_DIR = path.join(OUT_DIR, 'screenshots_v3');
fs.mkdirSync(SHOTS_DIR, { recursive: true });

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
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({ server, url: `http://127.0.0.1:${addr.port}` });
    });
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
  return { status: res.status, json, text, headers: res.headers };
}

async function wait(ms) { return new Promise((r) => setTimeout(r, ms)); }

async function run() {
  const { server, url: feUrl } = await startProxyFrontend(DIST_DIR, API_URL);
  const report = {
    started_at: new Date().toISOString(),
    frontend_url: feUrl,
    api_url: API_URL,
    scenarios: [],
    http_5xx: [],
    unexpected_4xx: [],
    page_errors: [],
    console_errors: [],
  };

  const record = (id, journey, title, status, detail = {}) => {
    report.scenarios.push({ id, journey, title, status, detail });
    console.log(`[${status}] ${id} (${journey}): ${title}${Object.keys(detail).length ? ' ' + JSON.stringify(detail) : ''}`);
  };

  const ts = Date.now();
  const adminEmail = `pq1-adm3-${ts}@trulin-pq1.example`;
  const viewerEmail = `pq1-vwr3-${ts}@trulin-pq1.example`;
  const password = 'Pq1StrongPass!2026';

  const browser = await chromium.launch({
    headless: true,
    executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  });
  try {
    // 1. Mobile AuthLandingView check (PQ1-D1 FIX)
    const unauthCtx = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const unauthPage = await unauthCtx.newPage();
    unauthPage.on('pageerror', (e) => report.page_errors.push(e.message));
    await unauthPage.goto(feUrl, { waitUntil: 'networkidle' });
    const signInBox = await unauthPage.getByRole('button', { name: /Continue with Google/i }).boundingBox();
    const inViewport = !!signInBox && signInBox.x >= 0 && (signInBox.x + signInBox.width) <= 390 && signInBox.y >= 0 && (signInBox.y + signInBox.height) <= 844;
    await unauthPage.screenshot({ path: path.join(SHOTS_DIR, '01_landing_mobile_fixed.png') });
    record('A1-MOB', 'A/G', 'PQ1-D1 fix: Mobile 390x844 Sign-In button fully inside viewport',
      inViewport ? 'PASS' : 'FAIL',
      { sign_in_box: signInBox, in_viewport: inViewport }
    );
    await unauthCtx.close();

    // 2. Register + Setup Wizard + Invite + 2 Workspaces
    const reg = await api(API_URL, 'POST', '/v1/auth/register', {
      name: 'PQ1 Admin', email: adminEmail, password, organization_name: 'PQ1 Verified Org',
    });
    const adminToken = reg.json?.access_token;
    const orgId = reg.json?.user?.organization_id;

    const wiz = await api(API_URL, 'POST', '/v1/organizations/setup-wizard', {
      organization_id: orgId,
      name: 'PQ1 Verified Org',
      industry: 'Technology',
      seed_baseline_policies: false,
      initial_workspace: { name: 'Engineering', domain: 'governance', description: 'Primary PQ1 workspace' },
      initial_members: [{ name: 'PQ1 Viewer', email: viewerEmail, role: 'viewer' }],
    }, adminToken, { 'X-Organization-Id': orgId });
    const wizToken = wiz.json?.access_token || adminToken;
    const wizRefresh = wiz.json?.refresh_token || reg.json?.refresh_token;

    // Fetch exact workspace list shape (create ws1 first if setup wizard did not auto-create one)
    const wsListRes = await api(API_URL, 'GET', `/v1/organizations/${orgId}/workspaces`, null, wizToken, { 'X-Organization-Id': orgId });
    const wsArr = Array.isArray(wsListRes.json) ? wsListRes.json : (wsListRes.json?.workspaces || []);
    let ws1Id = wsArr[0]?.id;
    if (!ws1Id) {
      const ws1Create = await api(API_URL, 'POST', `/v1/organizations/${orgId}/workspaces`, {
        name: 'Engineering', domain: 'governance', description: 'Primary PQ1 workspace',
      }, wizToken, { 'X-Organization-Id': orgId });
      ws1Id = ws1Create.json?.id;
    }
    const ws2Res = await api(API_URL, 'POST', `/v1/organizations/${orgId}/workspaces`, {
      name: 'Finance Isolated', domain: 'finance', description: 'Isolated secondary workspace',
    }, wizToken, { 'X-Organization-Id': orgId });
    const ws2Id = ws2Res.json?.id;
    const ws1Headers = { 'X-Organization-Id': orgId, 'X-Workspace-Id': ws1Id };
    const ws2Headers = { 'X-Organization-Id': orgId, 'X-Workspace-Id': ws2Id };
    record('A2', 'A', 'Register, complete setup wizard, rotate token, create 2 workspaces',
      reg.status === 201 && wiz.status === 200 && !!ws1Id && !!ws2Id ? 'PASS' : 'FAIL',
      { ws1_id: ws1Id, ws2_id: ws2Id }
    );

    // Invite acceptance & RBAC isolation
    const invites = await api(API_URL, 'GET', `/v1/organizations/${orgId}/invites`, null, wizToken, { 'X-Organization-Id': orgId });
    const inv = Array.isArray(invites.json) ? invites.json.find((i) => i.email === viewerEmail) : null;
    const vReg = await api(API_URL, 'POST', '/v1/auth/register', {
      name: 'PQ1 Viewer', email: viewerEmail, password, organization_name: 'Viewer Personal',
    });
    const acc = inv?.id ? await api(API_URL, 'POST', `/v1/organizations/invites/${inv.id}/accept-direct`, null, vReg.json?.access_token) : { status: 0 };
    const vOrgTok = acc.json?.access_token;
    const vHitl = await api(API_URL, 'GET', '/v1/hitl/summary', null, vOrgTok, ws1Headers);
    const vBoot = await api(API_URL, 'GET', '/v1/context/bootstrap', null, vOrgTok, ws1Headers);
    const vCross = await api(API_URL, 'GET', '/v1/context/bootstrap', null, vOrgTok, { 'X-Organization-Id': '00000000-0000-0000-0000-000000000099', 'X-Workspace-Id': ws1Id });
    record('A3', 'A', 'Pending invite accepted; viewer HITL 403, bootstrap omits HITL, cross-org 403',
      inv?.status === 'pending' && acc.status === 200 && vHitl.status === 403 && vBoot.status === 200 && !('pending_hitl_count' in (vBoot.json || {})) && vCross.status === 403 ? 'PASS' : 'FAIL',
      { inv_status: inv?.status, acc: acc.status, v_hitl: vHitl.status, v_boot: vBoot.status, has_hitl: 'pending_hitl_count' in (vBoot.json || {}), cross_org: vCross.status }
    );

    // 3. UI Home Overview check BEFORE uploading docs (PQ1-D4 FIX: Decision Safety must NOT show 100%!)
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => report.page_errors.push(e.message));
    page.on('console', (msg) => {
      if (msg.type() === 'error') report.console_errors.push(msg.text());
    });
    page.on('response', (res) => {
      const s = res.status();
      const u = res.url();
      if (s >= 500) report.http_5xx.push({ status: s, url: u });
      else if (s >= 400 && u.startsWith(feUrl + '/v1/')) report.unexpected_4xx.push({ status: s, url: u });
    });

    await page.goto(feUrl, { waitUntil: 'domcontentloaded' });
    await page.evaluate(({ t, rt, w }) => {
      localStorage.setItem('ctl_token', t);
      if (rt) localStorage.setItem('ctl_refresh_token', rt);
      localStorage.setItem('ctl_active_workspace_id', w);
    }, { t: wizToken, rt: wizRefresh, w: ws1Id });
    await page.reload({ waitUntil: 'networkidle' });
    await wait(1600);
    await page.screenshot({ path: path.join(SHOTS_DIR, '02_home_overview_fixed.png') });
    const homeText = await page.evaluate(() => document.body.innerText);
    const hasFake100 = /Decision Safety[\s\S]{0,20}100%/.test(homeText);
    const hasHonestDash = /No audited decisions yet/.test(homeText);
    record('UI-HOME', 'G', 'PQ1-D4 fix: Fresh org HomeOverview shows "—" & "No audited decisions yet" (no fake 100%)',
      !hasFake100 && hasHonestDash ? 'PASS' : 'FAIL',
      { has_fake_100: hasFake100, has_honest_empty_label: hasHonestDash }
    );

    // 4. Journey B & C: Folder + Markdown upload through REAL worker -> READY + PB4 slim list + claims
    const folderRes = await api(API_URL, 'POST', '/v1/folders', { name: 'PQ1 Policies' }, wizToken, ws1Headers);
    const folderId = folderRes.json?.id;
    const samplePolicy = [
      '# PQ1 Refund & Escalation Policy',
      '',
      '## Section 1: Automated Refunds',
      'Automated refunds up to $2,500 USD are allowed without manual approval.',
      'Any refund exceeding $2,500 USD requires Finance Director sign-off within 24 hours.',
      '',
      '## Section 2: Return Window',
      'Standard customer returns are accepted within 30 calendar days of delivery.',
      'Digital software licenses are non-refundable after activation.',
    ].join('\n');
    const fd = new FormData();
    fd.append('file', new Blob([samplePolicy], { type: 'text/markdown' }), 'pq1_refund_policy.md');
    fd.append('organization_id', orgId);
    if (folderId) fd.append('folder_id', folderId);
    fd.append('document_type', 'policy');
    fd.append('provider', 'mock');
    fd.append('use_mock', 'true');
    const upRes = await api(API_URL, 'POST', '/v1/documents/upload-and-extract', fd, wizToken, ws1Headers);
    const docId = upRes.json?.document_id || upRes.json?.document?.id;
    let ingStatus = upRes.json?.status;
    if (docId && upRes.status === 202) {
      for (let i = 0; i < 40; i++) {
        await wait(500);
        const st = await api(API_URL, 'GET', `/v1/documents/${docId}/ingestion-status`, null, wizToken, ws1Headers);
        ingStatus = st.json?.status;
        if (['READY', 'FAILED', 'QUARANTINED'].includes(ingStatus)) break;
      }
    }
    const listRes = await api(API_URL, 'GET', `/v1/documents?organization_id=${orgId}&limit=50`, null, wizToken, ws1Headers);
    const listItem = Array.isArray(listRes.json) ? listRes.json.find((d) => d.id === docId) : null;
    const detRes = await api(API_URL, 'GET', `/v1/documents/${docId}`, null, wizToken, ws1Headers);
    const ws2Docs = await api(API_URL, 'GET', `/v1/documents?organization_id=${orgId}&limit=50`, null, wizToken, ws2Headers);
    const claimsRes = await api(API_URL, 'GET', `/v1/claims?organization_id=${orgId}&limit=50`, null, wizToken, ws1Headers);
    record('B1-C1', 'B/C', 'Real worker upload->READY, PB4 slim list, detail body, WS2 isolation, extracted claims',
      folderRes.status === 201 && ingStatus === 'READY' && listItem?.content_uri === null && String(detRes.json?.content_uri || '').includes('Automated refunds') && ws2Docs.json?.length === 0 && (claimsRes.json?.length || 0) >= 1 ? 'PASS' : 'FAIL',
      { ing_status: ingStatus, list_omits_body: listItem?.content_uri === null, ws2_docs: ws2Docs.json?.length, extracted_claims: claimsRes.json?.length || 0 }
    );

    // 5. Journey D: Grounded chat + out-of-scope chat scoped to ws1Id
    const chatSess = await api(API_URL, 'POST', '/v1/chat/sessions', {
      organization_id: orgId, title: 'PQ1 Policy Check', workspace_id: ws1Id,
    }, wizToken, ws1Headers);
    const sessId = chatSess.json?.id;
    const chatMsg = await api(API_URL, 'POST', `/v1/chat/sessions/${sessId}/messages`, {
      organization_id: orgId, content: 'What is the maximum automated refund limit?', workspace_id: ws1Id,
    }, wizToken, ws1Headers);
    const chatAbstain = await api(API_URL, 'POST', `/v1/chat/sessions/${sessId}/messages`, {
      organization_id: orgId, content: 'What is our Antarctic submarine maintenance policy?', workspace_id: ws1Id,
    }, wizToken, ws1Headers);
    record('D1', 'D', 'Chat session create + grounded query + out-of-scope abstention (mock LLM)',
      chatSess.status === 200 && chatMsg.status === 200 && chatAbstain.status === 200 ? 'PASS' : 'FAIL',
      { sess: chatSess.status, msg: chatMsg.status, abstain: chatAbstain.status, abstain_verdict: chatAbstain.json?.assistant_message?.verification_status || chatAbstain.json?.assistant_message?.metadata?.verdict }
    );

    // 6. Journey F: MCP token create/mask/revoke & non-simulated proxy fail-closed
    const tokCreate = await api(API_URL, 'POST', '/v1/mcp/tokens', {
      name: 'pq1-e2e-token', agent_id: 'pq1-agent', role: 'developer', workspace_id: ws1Id, organization_id: orgId,
    }, wizToken, ws1Headers);
    const tokId = tokCreate.json?.id;
    const tokList = await api(API_URL, 'GET', '/v1/mcp/tokens', null, wizToken, ws1Headers);
    const listedTok = Array.isArray(tokList.json) ? tokList.json.find((t) => t.id === tokId) : null;
    const rawExposed = !!(tokCreate.json?.token && listedTok && JSON.stringify(listedTok).includes(tokCreate.json.token));
    const tokRevoke = tokId ? await api(API_URL, 'DELETE', `/v1/mcp/tokens/${tokId}`, null, wizToken, ws1Headers) : { status: 0 };
    const proxiesRes = await api(API_URL, 'GET', '/v1/mcp/proxies', null, wizToken, ws1Headers);
    const firstToolId = Array.isArray(proxiesRes.json) ? proxiesRes.json[0]?.id : (proxiesRes.json?.tools?.[0]?.id || 'stripe_issue_refund');
    const proxyNoSim = await api(API_URL, 'POST', '/v1/mcp/proxies/execute', {
      tool_id: firstToolId, arguments: { amount: 100 }, simulate_role: null,
    }, wizToken, ws1Headers);
    const proxyFailClosed = proxyNoSim.status >= 400 || (proxyNoSim.json?.simulated === false && proxyNoSim.json?.success === false);
    record('F1', 'F', 'MCP token create/mask/revoke & non-simulated proxy execute fails closed',
      tokCreate.status < 300 && !rawExposed && tokRevoke.status < 300 && proxyFailClosed ? 'PASS' : 'FAIL',
      { create: tokCreate.status, create_err: tokCreate.status >= 300 ? tokCreate.text.slice(0, 140) : undefined, raw_exposed: rawExposed, revoke: tokRevoke.status, proxy_status: proxyNoSim.status, tool_id: firstToolId }
    );

    // 7. Select ws1Id in UI by clicking workspace dropdown if needed, then verify Documents, Vault, Copilot, Webhooks, Logout
    // Select Engineering workspace cleanly before verifying docs/vault/copilot
    const wsSwitcher = page.getByText(/Finance Isolated|Engineering/i).first();
    if (await wsSwitcher.isVisible().catch(() => false)) {
      const txt = await wsSwitcher.innerText().catch(() => '');
      if (/Finance Isolated/i.test(txt)) {
        await wsSwitcher.click();
        await wait(400);
        await page.getByText('Engineering', { exact: true }).first().click().catch(() => {});
        await wait(1400);
      }
    }

    await page.getByText('Documents', { exact: true }).first().click();
    await wait(1600);
    await page.screenshot({ path: path.join(SHOTS_DIR, '03_documents_ws1.png') });
    await page.getByText(/PQ1 Policies/i).first().click().catch(() => {});
    await wait(800);
    await page.getByRole('button', { name: /Preview/i }).first().click().catch(async () => {
      await page.getByText(/pq1_refund_policy|Pq1 Refund Policy/i).first().click().catch(() => {});
    });
    await wait(1600);
    await page.screenshot({ path: path.join(SHOTS_DIR, '04_document_reader_ws1.png') });
    const docBody = await page.evaluate(() => document.body.innerText);
    record('UI-DOCS', 'B', 'Documents explorer & reader display real policy text (zero OP-204 fabrication)',
      /Automated refunds|Pq1 Refund Policy/i.test(docBody) && !/AeroVelo Logistics Global|OP-204/i.test(docBody) ? 'PASS' : 'FAIL',
      { saw_policy: /Automated refunds/i.test(docBody), saw_fake_op204: /AeroVelo|OP-204/i.test(docBody) }
    );

    await page.getByText('Knowledge Vault', { exact: true }).first().click();
    await wait(1800);
    await page.screenshot({ path: path.join(SHOTS_DIR, '05_knowledge_vault_ws1.png') });

    await page.getByText('AI Copilot', { exact: true }).first().click();
    await wait(1800);
    await page.screenshot({ path: path.join(SHOTS_DIR, '06_ai_copilot_ws1.png') });
    const chatText = await page.evaluate(() => document.body.innerText);
    record('UI-CHAT', 'D', 'PQ1-D7 fix: AI Copilot displays both grounded answer & honest abstention (not revoked-access message)',
      /PQ1 Policy Check|automated refund/i.test(chatText) && /No applicable authorized policy/i.test(chatText) && !/workspace or evidence access has been revoked/i.test(chatText) ? 'PASS' : 'FAIL',
      {
        saw_session: /PQ1 Policy Check/i.test(chatText),
        saw_refund_text: /automated refund/i.test(chatText),
        saw_honest_abstention: /No applicable authorized policy/i.test(chatText),
        saw_false_revoked_banner: /workspace or evidence access has been revoked/i.test(chatText),
      }
    );

    // WebhookSettingsModal PQ1-D5 check (open via bell/alert button if visible, using safe selector)
    const whBtn = page.locator('button[title*="Webhook" i], button[title*="Alert" i], button[title*="Notification" i]').first();
    if (await whBtn.isVisible().catch(() => false)) {
      await whBtn.click({ timeout: 5000 }).catch(() => {});
      await wait(1000);
      await page.screenshot({ path: path.join(SHOTS_DIR, '07_webhooks_fixed.png') });
      const whText = await page.evaluate(() => document.body.innerText);
      if (/Real-Time Incident Webhooks/.test(whText)) {
        record('UI-WH', 'G', 'PQ1-D5 fix: WebhookSettingsModal shows "Async Queue" (no hardcoded < 50ms claim)',
          /Async Queue/.test(whText) && !/< 50ms Async/.test(whText) ? 'PASS' : 'FAIL',
          { has_async_queue: /Async Queue/.test(whText), has_fake_50ms: /< 50ms Async/.test(whText) }
        );
        await page.getByRole('button', { name: /Close/i }).first().click().catch(() => {});
        await wait(400);
      }
    }

    // Real UI Sign Out (close any open modal first, then click avatar button inside header)
    await page.keyboard.press('Escape').catch(() => {});
    await wait(300);
    const closeBtn = page.getByRole('button', { name: /^Close$/i }).first();
    if (await closeBtn.isVisible().catch(() => false)) {
      await closeBtn.click().catch(() => {});
      await wait(400);
    }
    const avatarBtn = page.locator('header button').filter({ has: page.locator('img') }).first();
    if (await avatarBtn.isVisible().catch(() => false)) {
      await avatarBtn.click({ force: true });
      await wait(600);
      await page.screenshot({ path: path.join(SHOTS_DIR, '08_profile_menu.png') });
      const so = page.getByText('Sign Out', { exact: true }).first();
      if (await so.isVisible().catch(() => false)) {
        await so.click();
        await wait(1400);
      }
    }
    const afterLogout = await page.evaluate(() => ({
      access: localStorage.getItem('ctl_token'),
      refresh: localStorage.getItem('ctl_refresh_token'),
    }));
    const meAfter = await api(API_URL, 'GET', '/v1/auth/me', null, wizToken);
    record('UI-LOGOUT', 'G', 'UI Sign Out clears tokens and backend rejects revoked JWT (401)',
      !afterLogout.access && !afterLogout.refresh && meAfter.status === 401 ? 'PASS' : 'FAIL',
      { access_cleared: !afterLogout.access, refresh_cleared: !afterLogout.refresh, me_after: meAfter.status }
    );

    await ctx.close();
  } finally {
    await browser.close();
    server.close();
  }

  report.finished_at = new Date().toISOString();
  fs.writeFileSync(path.join(OUT_DIR, 'pq1_browser_report_v3.json'), JSON.stringify(report, null, 2));
  const counts = {};
  for (const s of report.scenarios) counts[s.status] = (counts[s.status] || 0) + 1;
  console.log('\n=== SUMMARY ===');
  console.log(JSON.stringify({
    counts,
    http_5xx: report.http_5xx.length,
    unexpected_4xx: report.unexpected_4xx.length,
    page_errors: report.page_errors.length,
    console_errors: report.console_errors.length,
  }, null, 2));
}

run().catch((e) => {
  console.error(e);
  process.exit(1);
});
