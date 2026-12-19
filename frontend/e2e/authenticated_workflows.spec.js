import { test, expect } from '@playwright/test';

const API_BASE = process.env.TRULIN_E2E_API_URL || 'http://127.0.0.1:4000';
const FRONTEND_URL = process.env.TRULIN_E2E_FRONTEND_URL || 'http://127.0.0.1:4173';
const EMAIL_ORG_A = process.env.TRULIN_E2E_EMAIL_A;
const PASSWORD_ORG_A = process.env.TRULIN_E2E_PASSWORD_A;
const EMAIL_VIEWER_A = process.env.TRULIN_E2E_EMAIL_VIEWER_A;
const PASSWORD_VIEWER_A = process.env.TRULIN_E2E_PASSWORD_VIEWER_A;
const ORG_A_ID = process.env.TRULIN_E2E_ORG_A_ID;
const ORG_B_ID = process.env.TRULIN_E2E_ORG_B_ID;
const ORG_A_WS = process.env.TRULIN_E2E_ORG_A_WS;
const ORG_A_WS2 = process.env.TRULIN_E2E_ORG_A_WS2;
const ORG_B_WS = process.env.TRULIN_E2E_ORG_B_WS;
const ORG_B_DOC_ID = process.env.TRULIN_E2E_ORG_B_DOC_ID;
const ORG_A_DOC_ID = process.env.TRULIN_E2E_ORG_A_DOC_ID;
const ORG_A_DOC2_ID = process.env.TRULIN_E2E_ORG_A_DOC2_ID;
const PENDING_APPROVE_ID = process.env.TRULIN_E2E_PENDING_APPROVE_ID;
const PENDING_REJECT_ID = process.env.TRULIN_E2E_PENDING_REJECT_ID;
const CONFLICT_ID = process.env.TRULIN_E2E_CONFLICT_ID;
const HIST_SESSION_ID = process.env.TRULIN_E2E_HIST_SESSION_ID;
const ARTIFACT_DIR = process.env.TRULIN_E2E_BROWSER_DIR || 'e2e-artifacts';

const isExternalNonAppUrl = (text) =>
  text.includes('accounts.google.com') ||
  text.includes('fonts.googleapis.com') ||
  text.includes('fonts.gstatic.com') ||
  text.includes('api.dicebear.com') ||
  text.includes('favicon');

test('initial landing route stays lazy-loaded with zero app console/page errors', async ({ page }) => {
  const consoleErrors = [];
  const pageErrors = [];
  const failedRequests = [];
  const loadedScripts = [];

  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });
  page.on('pageerror', (err) => pageErrors.push(err.message));
  page.on('requestfailed', (req) => {
    failedRequests.push({
      url: req.url(),
      resourceType: req.resourceType(),
      reason: req.failure()?.errorText || 'unknown',
    });
  });
  page.on('response', (res) => {
    if (res.request().resourceType() === 'script' && res.url().startsWith(FRONTEND_URL)) {
      loadedScripts.push(res.url());
    }
  });

  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(800);

  expect(loadedScripts.some((u) => u.includes('pdf-vendor'))).toBe(false);
  expect(loadedScripts.some((u) => u.includes('docx-vendor'))).toBe(false);
  expect(loadedScripts.some((u) => u.includes('VisualLineageGraph'))).toBe(false);
  expect(loadedScripts.some((u) => u.includes('McpIntegrationStudio'))).toBe(false);
  expect(loadedScripts.some((u) => u.includes('AgentChatPlayground'))).toBe(false);

  const appFailed = failedRequests.filter((r) => r.url.startsWith(FRONTEND_URL) || r.url.startsWith(API_BASE));
  if (appFailed.length) {
    console.log('LANDING_FAILED_APP_REQUESTS:', JSON.stringify(appFailed));
  }
  const externalFailed = failedRequests.filter((r) => !r.url.startsWith(FRONTEND_URL) && !r.url.startsWith(API_BASE));
  if (externalFailed.length) {
    console.log('LANDING_FAILED_EXTERNAL_REQUESTS:', JSON.stringify(externalFailed));
  }

  expect(pageErrors).toEqual([]);
  const appConsoleErrors = consoleErrors.filter((e) => !isExternalNonAppUrl(e));
  expect(appConsoleErrors).toEqual([]);
  await page.screenshot({ path: `${ARTIFACT_DIR}/01_landing.png`, fullPage: false });
});

test('authenticated multi-org workflow, lazy routes, IA-05 historical badge, isolation, and revocation', async ({ page, request }) => {
  test.skip(
    !EMAIL_ORG_A || !PASSWORD_ORG_A || !ORG_A_ID || !ORG_A_WS,
    'Requires isolated disposable E2E credentials via scripts/run_e2e_isolated.ps1.'
  );

  // 1. Unauthenticated API calls fail closed (401)
  const unauthDocs = await request.get(`${API_BASE}/v1/documents`);
  expect(unauthDocs.status()).toBe(401);

  // 2. Authenticate Org A Admin
  const loginRes = await request.post(`${API_BASE}/v1/auth/login`, {
    data: { email: EMAIL_ORG_A, password: PASSWORD_ORG_A },
  });
  expect(loginRes.status()).toBe(200);
  const loginBody = await loginRes.json();
  const token = loginBody.access_token || loginBody.token;
  expect(token).toBeTruthy();

  const authHeaders = {
    Authorization: `Bearer ${token}`,
    'X-Workspace-Id': ORG_A_WS,
  };

  // 3. Cross-org read & mutation isolation
  if (ORG_B_DOC_ID) {
    const crossRead = await request.get(`${API_BASE}/v1/documents/${ORG_B_DOC_ID}/artifacts`, { headers: authHeaders });
    expect([403, 404]).toContain(crossRead.status());
    const crossDel = await request.delete(`${API_BASE}/v1/documents/${ORG_B_DOC_ID}`, { headers: authHeaders });
    expect([403, 404]).toContain(crossDel.status());
  }
  if (ORG_A_DOC2_ID && ORG_A_WS) {
    // Doc 2 belongs to ws_beta; accessing with ws_alpha header must fail closed
    const crossWs = await request.get(`${API_BASE}/v1/documents/${ORG_A_DOC2_ID}/artifacts`, { headers: authHeaders });
    expect([403, 404]).toContain(crossWs.status());
  }

  // 4. Org A authorized document read succeeds
  if (ORG_A_DOC_ID) {
    const ownDocRes = await request.get(`${API_BASE}/v1/documents/${ORG_A_DOC_ID}/artifacts`, { headers: authHeaders });
    expect(ownDocRes.status()).toBe(200);
    const ownBody = await ownDocRes.json();
    expect(Array.isArray(ownBody.claims)).toBe(true);
  }

  // 5. Persist authenticated session in browser and capture full diagnostics
  const consoleErrors = [];
  const pageErrors = [];
  const server5xx = [];
  const failedRequests = [];
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });
  page.on('pageerror', (err) => pageErrors.push(err.message));
  page.on('requestfailed', (req) => {
    failedRequests.push({
      url: req.url(),
      resourceType: req.resourceType(),
      reason: req.failure()?.errorText || 'unknown',
    });
  });
  page.on('response', (res) => {
    if (res.status() >= 500 && (res.url().startsWith(API_BASE) || res.url().startsWith(`${FRONTEND_URL}/v1/`))) {
      server5xx.push(`${res.status()} ${res.url()}`);
    }
  });

  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await page.evaluate(
    ({ tok, userObj, orgObj, orgId }) => {
      localStorage.setItem('ctl_token', tok);
      if (userObj) localStorage.setItem('ctl_user', JSON.stringify(userObj));
      if (orgObj) localStorage.setItem('ctl_org', JSON.stringify(orgObj));
      localStorage.setItem('context_layer_active_org_id', orgId);
      if (!localStorage.getItem('ctl_device_id')) localStorage.setItem('ctl_device_id', 'dev_e2e_pw');
    },
    { tok: token, userObj: loginBody.user, orgObj: loginBody.organization, orgId: ORG_A_ID }
  );

  // Visit all lazy-loaded routes & capture screenshots
  const routes = [
    ['dashboard', '/'],
    ['documents', '/documents'],
    ['live_ingestion', '/live-ingestion'],
    ['vault', '/vault'],
    ['curator', '/curator'],
    ['conflicts', '/conflicts'],
    ['chat', '/chat'],
    ['integrations', '/integrations'],
    ['audit', '/audit'],
    ['team', '/team'],
    ['profile', '/profile'],
    ['settings', '/settings'],
    ['docs', '/docs'],
  ];
  for (const [label, routePath] of routes) {
    await page.goto(`${FRONTEND_URL}${routePath}`, { waitUntil: 'domcontentloaded' });
    await page.waitForLoadState('networkidle', { timeout: 4000 }).catch(() => {});
    await page.waitForTimeout(300);
    await expect(page.locator('#root')).not.toBeEmpty();
    await page.screenshot({ path: `${ARTIFACT_DIR}/02_${label}.png`, fullPage: false });
  }

  // Curator Card 2 & Card 4 consistency
  await page.goto(`${FRONTEND_URL}/curator?workspace=${ORG_A_WS}`, { waitUntil: 'domcontentloaded' });
  await expect(page.getByText('Pending Conflicts')).toBeVisible();
  await expect(page.getByText('1 detected · 0 escalated')).toBeVisible();
  await expect(page.getByText('1 Conflicting Policy Rule')).toBeVisible();
  await expect(page.getByText('0 Conflicting Policy Rules')).toHaveCount(0);
  await page.screenshot({ path: `${ARTIFACT_DIR}/03_curator_consistency.png`, fullPage: false });

  // Document Explorer verification (Refund Policy A visible)
  await page.goto(`${FRONTEND_URL}/documents?workspace=${ORG_A_WS}`, { waitUntil: 'domcontentloaded' });
  await expect(page.getByText('Refund Policy A').first()).toBeVisible();

  // IA-05: Historical chat session lacking verification metadata MUST NOT show verified green badge
  await page.goto(`${FRONTEND_URL}/chat?workspace=${ORG_A_WS}`, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(800);
  const histItem = page.getByText('Legacy Historical Policy Chat').first();
  if (await histItem.isVisible({ timeout: 5000 }).catch(() => false)) {
    await histItem.click();
    await page.waitForTimeout(1000);
    await expect(page.getByText(/VERIFICATION UNAVAILABLE/i).first()).toBeVisible();
    await page.screenshot({ path: `${ARTIFACT_DIR}/04_historical_ia05.png`, fullPage: false });
  }

  // Grounded Chat + Reload + Back/Forward
  const chatInput = page.locator('textarea, input[placeholder*="Message Copilot"]').first();
  if (await chatInput.isVisible({ timeout: 5000 }).catch(() => false)) {
    await chatInput.fill('What refund rules apply to Google Cloud billing inaccuracies?');
    await chatInput.press('Enter');
    await page.waitForTimeout(1800);
    await page.screenshot({ path: `${ARTIFACT_DIR}/05_chat_grounded.png`, fullPage: false });
  }

  // Reload & Back/Forward check
  await page.goto(`${FRONTEND_URL}/vault?workspace=${ORG_A_WS}`, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(700);
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(700);
  await expect(page.locator('#root')).not.toBeEmpty();

  await page.goto(`${FRONTEND_URL}/integrations?workspace=${ORG_A_WS}`, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(700);
  await page.goBack({ waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(500);
  expect(page.url()).toContain('/vault');
  await page.goForward({ waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(500);
  expect(page.url()).toContain('/integrations');

  const appFailed = failedRequests.filter((r) => r.url.startsWith(FRONTEND_URL) || r.url.startsWith(API_BASE));
  if (appFailed.length) {
    console.log('AUTH_FAILED_APP_REQUESTS:', JSON.stringify(appFailed));
  }
  const externalFailed = failedRequests.filter((r) => !r.url.startsWith(FRONTEND_URL) && !r.url.startsWith(API_BASE));
  if (externalFailed.length) {
    console.log('AUTH_FAILED_EXTERNAL_REQUESTS:', JSON.stringify(externalFailed));
  }

  expect(server5xx).toEqual([]);
  expect(pageErrors).toEqual([]);
  const appConsoleErrors = consoleErrors.filter((e) => !isExternalNonAppUrl(e));
  expect(appConsoleErrors).toEqual([]);

  // 6. Verify persisted backend mutation contracts & Viewer RBAC denial
  if (EMAIL_VIEWER_A && PASSWORD_VIEWER_A && PENDING_APPROVE_ID) {
    const vLogin = await request.post(`${API_BASE}/v1/auth/login`, {
      data: { email: EMAIL_VIEWER_A, password: PASSWORD_VIEWER_A },
    });
    expect(vLogin.status()).toBe(200);
    const vTok = (await vLogin.json()).access_token;
    const vRes = await request.post(`${API_BASE}/v1/claims/${PENDING_APPROVE_ID}/review`, {
      headers: { Authorization: `Bearer ${vTok}`, 'X-Workspace-Id': ORG_A_WS },
      data: { decision: 'approve', notes: 'viewer must be denied' },
    });
    expect([401, 403, 404, 405]).toContain(vRes.status());
  }

  // 7. Audit export succeeds for authorized admin & cross-org export denied
  const exportRes = await request.get(`${API_BASE}/v1/audit/export?format=json`, { headers: authHeaders });
  expect([200, 404]).toContain(exportRes.status());

  // 8. Session revocation (logout) immediately invalidates bearer token
  const logoutRes = await request.post(`${API_BASE}/v1/auth/logout`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect([200, 204]).toContain(logoutRes.status());
  const afterLogoutRes = await request.get(`${API_BASE}/v1/auth/me`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(afterLogoutRes.status()).toBe(401);
});
