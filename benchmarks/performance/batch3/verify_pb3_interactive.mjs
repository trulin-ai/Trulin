/**
 * PB3 Interactive Real-Chrome E2E Verification (FIX 5)
 *
 * Runs against a real disposable PostgreSQL 16 + FastAPI backend serving the
 * production frontend/dist bundle. Captures screenshots, DOM assertions,
 * chunk-loading evidence, Iconify request counts, console/page errors, and
 * isolated lazy-modal loading/error/retry/logout-during-load checks.
 *
 * Zero application API mocking is used for core user flows. External hosts
 * (including api.iconify.design) are deterministically intercepted offline so
 * zero external network calls occur; Iconify requests are counted so
 * zero_dead_iconify_requests is non-vacuous.
 */

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require('B:/Trulin/frontend/node_modules/@playwright/test');

const DIST_DIR = process.env.PB3_DIST_DIR || 'B:/Trulin/frontend/dist';
const API_URL = process.env.PB3_API_URL;
const OUT_DIR = process.env.PB3_OUT_DIR || 'B:/Trulin/verify-artifacts/pb3-corr-20261228';
const EMAIL = process.env.PB3_E2E_EMAIL;
const PASSWORD = process.env.PB3_E2E_PASSWORD;
const NEW_USER_EMAIL = process.env.PB3_NEW_EMAIL;
const NEW_USER_PASSWORD = process.env.PB3_NEW_PASSWORD;
const PDF_PATH = process.env.PB3_PDF_PATH || path.join(OUT_DIR, 'fixtures', 'pb3_sample.pdf');
const DOCX_PATH = process.env.PB3_DOCX_PATH || path.join(OUT_DIR, 'fixtures', 'pb3_sample.docx');

if (!API_URL || !EMAIL || !PASSWORD) {
  throw new Error('Missing PB3_API_URL / PB3_E2E_EMAIL / PB3_E2E_PASSWORD');
}

const SHOTS_DIR = path.join(OUT_DIR, 'screenshots');
fs.mkdirSync(SHOTS_DIR, { recursive: true });

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.json': 'application/json',
  '.wasm': 'application/wasm',
};

const DEAD_ICON_FRAGMENTS = [
  'logos/confluent', 'simple-icons/cyera', 'logos/dagster', 'simple-icons/dremio',
  'logos/dremio', 'simple-icons/domo', 'logos/domo', 'simple-icons/fivetran',
  'logos/fivetran', 'simple-icons/openlineage', 'logos/openlineage',
  'logos/google-bigquery', 'simple-icons/glean',
];

function startProxyFrontend(distDir, apiBase) {
  const apiUrl = new URL(apiBase);
  const server = http.createServer((req, res) => {
    const reqUrl = req.url || '/';
    if (reqUrl.startsWith('/v1/')) {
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

async function apiLogin(email, password) {
  const res = await fetch(`${API_URL}/v1/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
  if (!res.ok) throw new Error(`API login failed for ${email}: HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

async function uploadFixtureDocument(token, orgId, wsId, filePath, filename, mimeType, title) {
  const bytes = fs.readFileSync(filePath);
  const form = new FormData();
  form.append('file', new Blob([bytes], { type: mimeType }), filename);
  form.append('organization_id', orgId);
  form.append('title', title);
  form.append('document_type', 'policy');
  form.append('sync', 'true');
  const res = await fetch(`${API_URL}/v1/documents/upload`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'X-Organization-Id': orgId,
      'X-Workspace-Id': wsId,
    },
    body: form,
  });
  const text = await res.text();
  if (!res.ok) {
    throw new Error(`Upload failed (${filename}): HTTP ${res.status} ${text}`);
  }
  return JSON.parse(text);
}

async function attachOfflineAndTelemetry(context, page, origin, report, options = {}) {
  await context.route('**/*', async (route) => {
    const reqUrl = route.request().url();
    let u;
    try {
      u = new URL(reqUrl);
    } catch {
      return route.continue();
    }
    if (options.customHandler) {
      const handled = await options.customHandler(route, u);
      if (handled) return;
    }
    if (u.origin !== origin && !reqUrl.startsWith('data:') && !reqUrl.startsWith('blob:')) {
      if (u.hostname === 'api.iconify.design') {
        report.iconify_requests.push(u.pathname);
        if (DEAD_ICON_FRAGMENTS.some((d) => u.pathname.includes(d))) {
          report.dead_iconify_requests.push(u.pathname);
        }
        return route.fulfill({ status: 404, body: 'offline-blocked' });
      }
      return route.fulfill({ status: 204, body: '' });
    }
    return route.continue();
  });
  page.on('pageerror', (err) => report.page_errors.push(err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      const txt = msg.text();
      if (!txt.includes('api.iconify.design') && !txt.includes('Failed to load resource: the server responded with a status of 404')) {
        report.console_errors.push(txt);
      }
    }
  });
  page.on('response', (resp) => {
    const respUrl = resp.url();
    if (respUrl.startsWith(origin) && resp.status() >= 500) {
      report.http_5xx.push({ path: new URL(respUrl).pathname, status: resp.status() });
    }
    if (respUrl.startsWith(origin) && respUrl.endsWith('.js')) {
      const p = new URL(respUrl).pathname;
      if (!report.loaded_chunks.includes(p)) report.loaded_chunks.push(p);
    }
  });
}

async function seedAuth(context, token, user, orgId, wsId) {
  await context.addInitScript(({ t, u, oid, wid }) => {
    if (sessionStorage.getItem('__pb3_seed_once')) return;
    sessionStorage.setItem('__pb3_seed_once', '1');
    localStorage.setItem('ctl_token', t);
    localStorage.setItem('ctl_user', JSON.stringify(u));
    if (oid) localStorage.setItem('context_layer_active_org_id', oid);
    if (wid) localStorage.setItem('context_layer_active_ws_id', wid);
  }, { t: token, u: user, oid: orgId, wid: wsId });
}

async function openDocumentsAndPreview(page, titleText) {
  // Navigate to Documents tab
  await page.locator('header.global-top-bar nav button', { hasText: 'Documents' }).click();
  await page.getByText(titleText, { exact: false }).first().waitFor({ state: 'visible', timeout: 15000 });
  // Find the row containing titleText and click its Preview button
  const row = page.locator('tr', { hasText: titleText }).first();
  if (await row.count()) {
    const previewBtn = row.locator('button', { hasText: /Preview/i }).first();
    if (await previewBtn.count()) {
      await previewBtn.click();
      return;
    }
  }
  await page.getByText(titleText, { exact: false }).first().click();
}

async function main() {
  const { server, url } = await startProxyFrontend(DIST_DIR, API_URL);
  const browser = await chromium.launch({ channel: 'chrome', headless: true });

  const report = {
    started_at: new Date().toISOString(),
    frontend_url: url,
    api_url: API_URL,
    prior_failure_diagnosis: {
      previous_check: 'live_connectors_loaded=false (13/14)',
      root_cause: 'Test-fixture defect: App.jsx requires activeOrg.setup_completed === true before rendering Live Connectors instead of the onboarding setup gate. Previously seeded disposable org did not set setup_completed=true.',
    },
    static_wiring_notes: {
      organization_settings_modal: 'OrganizationSettingsModal is kept lazy-loaded via ResilientModalBoundary in App.jsx, but no UI button currently calls setIsOrgSettingsModalOpen(true). Clicking Workspace Settings navigates to activeTab="settings" (WorkspaceSettingsStudio / OrganizationSettingsStudio).',
      sign_in_modal: 'SignInModal opens from the session-superseded security dialog (App.jsx setIsAuthModalOpen(true)). Unauthenticated users see AuthLandingView.',
    },
    checks: {},
    details: {},
    page_errors: [],
    console_errors: [],
    http_5xx: [],
    iconify_requests: [],
    dead_iconify_requests: [],
    loaded_chunks: [],
    screenshots: [],
  };

  const shot = async (page, name) => {
    const full = path.join(SHOTS_DIR, name);
    await page.screenshot({ path: full, fullPage: false });
    report.screenshots.push(name);
    return name;
  };

  try {
    // 1. Login & upload real binary PDF + DOCX fixtures
    const loginData = await apiLogin(EMAIL, PASSWORD);
    const token = loginData.access_token || loginData.token;
    const user = loginData.user;
    const orgId = user?.organization_id || loginData.organization?.id;
    const orgRes = await fetch(`${API_URL}/v1/organizations/my-organizations`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    const orgs = await orgRes.json();
    const activeOrg = Array.isArray(orgs) ? (orgs.find((o) => o.id === orgId) || orgs[0]) : null;
    const wsRes = await fetch(`${API_URL}/v1/organizations/${orgId}/workspaces`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    const wsList = wsRes.ok ? await wsRes.json() : [];
    const wsId = (Array.isArray(wsList) && wsList[0]?.id) || activeOrg?.workspaces?.[0]?.id || user?.active_workspace_id || 'ws-pb3-ready';
    report.details.org_setup_completed = activeOrg?.setup_completed;
    report.details.workspace_id = wsId;
    report.checks.backend_login = Boolean(token && orgId);

    const pdfUpload = await uploadFixtureDocument(token, orgId, wsId, PDF_PATH, 'pb3_sample.pdf', 'application/pdf', 'PB3 Binary PDF Sample');
    const docxUpload = await uploadFixtureDocument(token, orgId, wsId, DOCX_PATH, 'pb3_sample.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'PB3 Binary DOCX Sample');
    report.details.pdf_upload = { document_id: pdfUpload.document_id || pdfUpload.id, status: pdfUpload.status };
    report.details.docx_upload = { document_id: docxUpload.document_id || docxUpload.id, status: docxUpload.status };
    report.checks.binary_fixtures_uploaded = true;

    // 2. Main authenticated session context
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    await attachOfflineAndTelemetry(context, page, url, report);
    await seedAuth(context, token, user, orgId, wsId);

    await page.goto(`${url}/`, { waitUntil: 'networkidle' });
    await page.waitForSelector('header.global-top-bar', { timeout: 15000 });
    await page.waitForTimeout(500);
    await shot(page, '01_home.png');
    report.checks.authenticated_home_loaded = true;
    report.checks.no_pdf_vendor_on_home = !report.loaded_chunks.some((c) => c.includes('pdf-vendor'));
    report.checks.no_docx_vendor_on_home = !report.loaded_chunks.some((c) => c.includes('docx-vendor'));
    report.checks.no_lazy_modals_on_home = !report.loaded_chunks.some((c) => /Modal-|AssetInspectorDrawer-/.test(c));

    // 3. Documents tab (still zero pdf/docx vendor chunks)
    await page.locator('header.global-top-bar nav button', { hasText: 'Documents' }).click();
    await page.getByText('PB3 Binary PDF Sample', { exact: false }).first().waitFor({ state: 'visible', timeout: 15000 });
    await page.waitForTimeout(300);
    await shot(page, '02_documents.png');
    report.checks.documents_tab_loaded = report.loaded_chunks.some((c) => c.includes('DocumentWorkspaceExplorer'));
    report.checks.no_pdf_vendor_on_documents = !report.loaded_chunks.some((c) => c.includes('pdf-vendor'));
    report.checks.no_docx_vendor_on_documents = !report.loaded_chunks.some((c) => c.includes('docx-vendor'));

    // 4. Actual binary PDF preview inside DocumentReader
    await openDocumentsAndPreview(page, 'PB3 Binary PDF Sample');
    await page.waitForTimeout(2000);
    const pdfHasCanvas = (await page.locator('canvas').count()) > 0;
    const pdfCanvasSizes = await page.evaluate(() =>
      Array.from(document.querySelectorAll('canvas')).map((c) => ({ w: c.width, h: c.height }))
    );
    await shot(page, '03_pdf_preview.png');
    report.details.pdf_preview = { has_canvas: pdfHasCanvas, canvases: pdfCanvasSizes, pdf_vendor_loaded: report.loaded_chunks.some((c) => c.includes('pdf-vendor')) };
    report.checks.pdf_preview_loads_vendor = report.loaded_chunks.some((c) => c.includes('pdf-vendor'));
    report.checks.pdf_preview_renders_canvas = pdfHasCanvas && pdfCanvasSizes.some((c) => c.w > 0 && c.h > 0);
    // Close reader
    await page.keyboard.press('Escape');
    const closeBtn1 = page.locator('button[aria-label*="Close" i], button:has-text("Back")').first();
    if (await closeBtn1.count() && await closeBtn1.isVisible()) await closeBtn1.click().catch(() => {});
    await page.waitForTimeout(300);

    // 5. Actual binary DOCX preview inside DocumentReader
    await openDocumentsAndPreview(page, 'PB3 Binary DOCX Sample');
    await page.getByText('PB3 DOCX Test Content', { exact: false }).first().waitFor({ state: 'visible', timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(600);
    const docxBodyText = await page.innerText('body');
    const docxTextRendered = docxBodyText.includes('PB3 DOCX Test Content');
    await shot(page, '04_docx_preview.png');
    report.details.docx_preview = { text_rendered: docxTextRendered, docx_vendor_loaded: report.loaded_chunks.some((c) => c.includes('docx-vendor')) };
    report.checks.docx_preview_loads_vendor = report.loaded_chunks.some((c) => c.includes('docx-vendor'));
    report.checks.docx_preview_renders_content = docxTextRendered;
    await page.keyboard.press('Escape');
    const closeBtn2 = page.locator('button[aria-label*="Close" i], button:has-text("Back")').first();
    if (await closeBtn2.count() && await closeBtn2.isVisible()) await closeBtn2.click().catch(() => {});
    await page.waitForTimeout(300);

    // 6. Live Connectors Hub navigation
    await page.locator('aside').first().hover();
    await page.waitForTimeout(450);
    await page.locator('aside button[title="Documents"]').click();
    await page.waitForTimeout(400);
    const liveBtn = page.locator('aside button', { hasText: 'Live Connectors' }).first();
    await liveBtn.waitFor({ state: 'visible', timeout: 8000 });
    await liveBtn.click();
    await page.getByText('Live Connectors', { exact: false }).first().waitFor({ state: 'visible', timeout: 10000 });
    await page.waitForTimeout(1000);
    await shot(page, '05_live_connectors.png');
    report.checks.live_connectors_loaded = report.loaded_chunks.some((c) => c.includes('LiveConnectorsHub'));

    // 7. Connect Data Source Wizard opening (exercises ConnectorIcon across catalog)
    const connectBtn = page.locator('button', { hasText: /Connect source/i }).first();
    await connectBtn.waitFor({ state: 'visible', timeout: 8000 });
    await connectBtn.click();
    await page.waitForTimeout(1500);
    await shot(page, '06_connect_wizard.png');
    report.checks.connect_wizard_loaded = report.loaded_chunks.some((c) => c.includes('ConnectDataSourceWizard'));
    report.details.iconify_request_count = report.iconify_requests.length;
    report.checks.iconify_requests_non_vacuous = report.iconify_requests.length > 0;
    report.checks.zero_dead_iconify_requests = report.dead_iconify_requests.length === 0;
    // Close wizard
    await page.keyboard.press('Escape');
    const wizClose = page.locator('button[aria-label*="Close" i], button:has-text("Cancel")').first();
    if (await wizClose.count() && await wizClose.isVisible()) await wizClose.click().catch(() => {});
    await page.waitForTimeout(300);

    // 8. HITL Escalation Modal via Command Palette
    await page.keyboard.press('Control+k');
    await page.waitForTimeout(400);
    await page.keyboard.type('Human-in-the-Loop Escalations');
    await page.waitForTimeout(300);
    await page.keyboard.press('Enter');
    await page.waitForTimeout(1000);
    await shot(page, '07_hitl_modal.png');
    report.checks.hitl_modal_loaded = report.loaded_chunks.some((c) => c.includes('HitlEscalationModal'));
    // HitlEscalationModal closes on backdrop click (no Escape listener or aria-label on X)
    await page.mouse.click(20, 20);
    await page.waitForTimeout(400);

    // 9. Workspace/Organization Settings tab via profile menu
    await page.locator('button[aria-label="User profile menu"]').click();
    await page.waitForTimeout(250);
    await page.locator('button', { hasText: 'Workspace Settings' }).first().click();
    await page.waitForTimeout(900);
    await shot(page, '08_org_settings.png');
    report.checks.org_settings_tab_loaded = report.loaded_chunks.some((c) => /WorkspaceSettingsStudio|OrganizationSettings/.test(c));

    // 10. RBAC Matrix Modal normal open/close
    await page.locator('button[aria-label="User profile menu"]').click();
    await page.waitForTimeout(250);
    await page.locator('button', { hasText: 'RBAC Matrix' }).first().click();
    await page.waitForTimeout(1000);
    await shot(page, '09_rbac_modal.png');
    report.checks.rbac_modal_loaded = report.loaded_chunks.some((c) => c.includes('RbacMatrixModal'));
    await page.mouse.click(20, 20);
    await page.waitForTimeout(300);
    await context.close();

    // 11. Organization Setup Wizard (separate org with setup_completed=false)
    if (NEW_USER_EMAIL && NEW_USER_PASSWORD) {
      const regData = await apiLogin(NEW_USER_EMAIL, NEW_USER_PASSWORD);
      const regToken = regData.access_token || regData.token;
      const regUser = regData.user;
      const regOrgId = regUser?.organization_id || regData.organization?.id;
      const setupCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const setupPage = await setupCtx.newPage();
      const setupChunks = [];
      setupPage.on('response', (resp) => {
        if (resp.url().startsWith(url) && resp.url().endsWith('.js')) setupChunks.push(new URL(resp.url()).pathname);
      });
      await attachOfflineAndTelemetry(setupCtx, setupPage, url, report);
      await seedAuth(setupCtx, regToken, regUser, regOrgId, 'ws-pending');
      await setupPage.goto(`${url}/`, { waitUntil: 'networkidle' });
      await setupPage.waitForSelector('header.global-top-bar', { timeout: 15000 });
      await setupPage.waitForTimeout(500);
      await setupPage.locator('header.global-top-bar nav button', { hasText: 'Documents' }).click();
      await setupPage.waitForTimeout(800);
      await shot(setupPage, '10_setup_gate_or_wizard.png');
      const gateText = await setupPage.innerText('body');
      report.details.setup_gate_visible = /Set Up Your Organization|Setup Wizard|Complete Setup/i.test(gateText);
      report.checks.setup_gate_observed = report.details.setup_gate_visible || setupChunks.some((c) => c.includes('OrganizationSetupWizardModal'));
      await setupCtx.close();
    }

    // 12. Unauthenticated Sign-In landing view
    const anonCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const anonPage = await anonCtx.newPage();
    await attachOfflineAndTelemetry(anonCtx, anonPage, url, report);
    await anonPage.goto(`${url}/`, { waitUntil: 'networkidle' });
    await anonPage.waitForTimeout(600);
    await shot(anonPage, '11_signin_landing.png');
    report.checks.logged_out_shows_landing = (await anonPage.locator('text=/Sign in|Continue with Google/i').count()) > 0;
    await anonCtx.close();

    // 13. ISOLATED Lazy loading feedback + scoped chunk-load failure + Retry recovery
    {
      let rbacAttempts = 0;
      const errCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const errPage = await errCtx.newPage();
      await attachOfflineAndTelemetry(errCtx, errPage, url, report, {
        customHandler: async (route, u) => {
          if (u.origin === url && u.pathname.includes('RbacMatrixModal')) {
            rbacAttempts += 1;
            if (rbacAttempts === 1) {
              // Hold briefly so loading UI is visibly rendered, then fail chunk load
              await new Promise((r) => setTimeout(r, 700));
              await route.abort('failed');
              return true;
            }
          }
          return false;
        },
      });
      await seedAuth(errCtx, token, user, orgId, wsId);
      await errPage.goto(`${url}/`, { waitUntil: 'networkidle' });
      await errPage.waitForSelector('header.global-top-bar', { timeout: 15000 });
      await errPage.locator('button[aria-label="User profile menu"]').click();
      await errPage.locator('button', { hasText: 'RBAC Matrix' }).first().click();

      // Assert accessible loading dialog appears
      await errPage.locator('[data-testid="lazy-modal-loading"][aria-busy="true"]').waitFor({ state: 'visible', timeout: 2000 });
      await shot(errPage, '12_lazy_loading.png');
      report.checks.lazy_loading_feedback_visible = true;

      // Wait for scoped error dialog after aborted chunk load
      await errPage.locator('[data-testid="lazy-modal-error"][role="alertdialog"]').waitFor({ state: 'visible', timeout: 5000 });
      const tokenAfterErr = await errPage.evaluate(() => localStorage.getItem('ctl_token'));
      await shot(errPage, '13_lazy_error_retry.png');
      report.checks.lazy_error_scoped_no_session_wipe = Boolean(tokenAfterErr);

      // Click Retry -> real second network request loads RbacMatrixModal cleanly!
      await errPage.locator('[data-testid="lazy-modal-retry"]').click();
      await errPage.waitForTimeout(1000);
      const errorStillVisible = await errPage.locator('[data-testid="lazy-modal-error"]').count();
      const tokenAfterRetry = await errPage.evaluate(() => localStorage.getItem('ctl_token'));
      await shot(errPage, '14_rbac_recovered.png');
      report.details.rbac_retry_attempts = rbacAttempts;
      report.checks.lazy_retry_recovered = rbacAttempts >= 2 && errorStillVisible === 0 && Boolean(tokenAfterRetry);
      await errCtx.close();
    }

    // 14. ISOLATED Logout during pending lazy modal load (stale completion dropped)
    {
      let releaseChunk;
      const held = new Promise((r) => { releaseChunk = r; });
      let sawHold = false;
      const loCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const loPage = await loCtx.newPage();
      await attachOfflineAndTelemetry(loCtx, loPage, url, report, {
        customHandler: async (route, u) => {
          if (u.origin === url && u.pathname.includes('RbacMatrixModal')) {
            sawHold = true;
            await held;
            await route.continue();
            return true;
          }
          return false;
        },
      });
      await seedAuth(loCtx, token, user, orgId, wsId);
      await loPage.goto(`${url}/`, { waitUntil: 'networkidle' });
      await loPage.waitForSelector('header.global-top-bar', { timeout: 15000 });
      await loPage.locator('button[aria-label="User profile menu"]').click();
      await loPage.locator('button', { hasText: 'RBAC Matrix' }).first().click();
      await loPage.locator('[data-testid="lazy-modal-loading"]').waitFor({ state: 'visible', timeout: 3000 });

      // Trigger REAL cross-tab logout via ctl_sync_channel while RbacMatrixModal chunk request is STILL pending!
      await loPage.evaluate(() => {
        const bc = new BroadcastChannel('ctl_sync_channel');
        bc.postMessage({ type: 'AUTH_LOGOUT', payload: null, sourceTabId: 'pb3-e2e-second-tab' });
        bc.close();
      });
      await loPage.locator('text=/Sign in|Continue with Google/i').first().waitFor({ state: 'visible', timeout: 5000 });

      // Now release the pending chunk response -> stale modal MUST NOT appear
      releaseChunk();
      await loPage.waitForTimeout(600);
      const bodyAfterRelease = await loPage.innerText('body');
      const tokenAfterLogout = await loPage.evaluate(() => localStorage.getItem('ctl_token'));
      const staleModalVisible = /RBAC Permissions Matrix|Role Permissions Matrix/i.test(bodyAfterRelease);
      await shot(loPage, '15_logout_during_lazy.png');
      report.details.logout_during_lazy = {
        mechanism: 'cross-tab BroadcastChannel ctl_sync_channel AUTH_LOGOUT while chunk held in-flight',
        saw_hold: sawHold,
        token_cleared: !tokenAfterLogout,
        stale_modal_visible: staleModalVisible,
      };
      report.checks.logout_drops_stale_lazy_modal = sawHold && !tokenAfterLogout && !staleModalVisible;
      await loCtx.close();
    }

    report.checks.zero_page_errors = report.page_errors.length === 0;
    report.checks.zero_http_5xx = report.http_5xx.length === 0;
    report.passed = Object.values(report.checks).every(Boolean);

    fs.writeFileSync(path.join(OUT_DIR, 'browser_interactive_report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({
      passed: report.passed,
      checks: report.checks,
      iconify_request_count: report.iconify_requests.length,
      dead_iconify_count: report.dead_iconify_requests.length,
      page_errors: report.page_errors,
      http_5xx: report.http_5xx,
      screenshots_count: report.screenshots.length,
    }, null, 2));
    if (!report.passed) process.exitCode = 1;
  } finally {
    await browser.close();
    server.closeAllConnections?.();
    server.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
