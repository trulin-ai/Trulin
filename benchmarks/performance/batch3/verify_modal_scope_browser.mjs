/**
 * PB3 Final Modal-Scope Targeted Browser Verification
 *
 * Verifies real application transitions against disposable PostgreSQL 16 + FastAPI:
 * 1. Real org switch (POST /v1/organizations/{id}/switch) while a lazy modal import is pending:
 *    - zero replacement chunk requests
 *    - releasing the old import does not reopen the modal
 *    - explicit reopening under the new org works normally
 * 2. Real org switch while a lazy modal is already rendered:
 *    - modal closes immediately and stays closed with zero new imports
 * 3. Real logout (Sign Out button -> closeScopeBoundModals + POST /v1/auth/logout + localStorage removal)
 *    while a lazy modal import is pending:
 *    - ctl_token & ctl_refresh_token are both cleared
 *    - releasing the old import does not reopen the modal
 *    - page reload stays logged out
 *    - subsequent login does not automatically reopen the modal
 *    - explicit reopening works normally
 * 4. Loading feedback, chunk-abort error dialog, and Retry recovery within an unchanged scope.
 */

import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require('B:/Trulin/frontend/node_modules/@playwright/test');

const DIST_DIR = process.env.PB3_DIST_DIR || 'B:/Trulin/frontend/dist';
const API_URL = process.env.PB3_API_URL;
const OUT_DIR = process.env.PB3_OUT_DIR || 'B:/Trulin/verify-artifacts/pb3-modal-scope-20261229';
const EMAIL = process.env.PB3_SCOPE_EMAIL;
const PASSWORD = process.env.PB3_SCOPE_PASSWORD;
const ORG_A_ID = process.env.PB3_ORG_A_ID;
const ORG_A_NAME = process.env.PB3_ORG_A_NAME || 'PB3 Org Alpha';
const ORG_B_ID = process.env.PB3_ORG_B_ID;
const ORG_B_NAME = process.env.PB3_ORG_B_NAME || 'PB3 Org Beta';

if (!API_URL || !EMAIL || !PASSWORD || !ORG_A_ID || !ORG_B_ID) {
  throw new Error('Missing required env vars for modal-scope browser verification');
}

const SHOTS_DIR = path.join(OUT_DIR, 'screenshots');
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
  if (!res.ok) throw new Error(`API login failed: HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

async function triggerOrgSwitchViaDom(page, targetOrgName) {
  // Open the org switcher dropdown button inside header (even while loading overlay backdrop is mounted,
  // DOM click invokes the exact React onClick handler for handleSwitchOrganization).
  await page.evaluate((orgName) => {
    const header = document.querySelector('header.global-top-bar');
    if (!header) throw new Error('Missing header.global-top-bar');
    const buttons = Array.from(header.querySelectorAll('button'));
    const orgTrigger = buttons.find((b) => b.textContent && (b.textContent.includes('PB3 Org Alpha') || b.textContent.includes('PB3 Org Beta')));
    if (!orgTrigger) throw new Error('Missing org switcher trigger button');
    orgTrigger.click();
  }, targetOrgName);
  await page.waitForTimeout(200);
  const clicked = await page.evaluate((orgName) => {
    const buttons = Array.from(document.querySelectorAll('header.global-top-bar button'));
    // Dropdown item button contains targetOrgName inside the menu
    const candidates = buttons.filter((b) => b.textContent && b.textContent.includes(orgName));
    const target = candidates[candidates.length - 1];
    if (!target) return false;
    target.click();
    return true;
  }, targetOrgName);
  if (!clicked) throw new Error(`Could not find org switch button for ${targetOrgName}`);
}

async function triggerSignOutViaDom(page) {
  await page.evaluate(() => {
    const btn = document.querySelector('button[aria-label="User profile menu"]');
    if (!btn) throw new Error('Missing User profile menu button');
    btn.click();
  });
  await page.waitForTimeout(200);
  const clicked = await page.evaluate(() => {
    const btns = Array.from(document.querySelectorAll('button'));
    const signOut = btns.find((b) => /Sign Out|Log Out/i.test(b.textContent || ''));
    if (!signOut) return false;
    signOut.click();
    return true;
  });
  if (!clicked) throw new Error('Could not find Sign Out button');
}

async function main() {
  const { server, url } = await startProxyFrontend(DIST_DIR, API_URL);
  const browser = await chromium.launch({ channel: 'chrome', headless: true });

  const report = {
    started_at: new Date().toISOString(),
    frontend_url: url,
    api_url: API_URL,
    checks: {},
    details: {},
    page_errors: [],
    unauthorized_requests: [],
    api_events: [],
    screenshots: [],
  };

  const shot = async (page, name) => {
    await page.screenshot({ path: path.join(SHOTS_DIR, name), fullPage: false });
    report.screenshots.push(name);
  };

  const attachCommon = async (context, page, onChunk, isOrgSwitchPending = () => false) => {
    await context.route('**/*', async (route) => {
      const reqUrl = route.request().url();
      let u;
      try { u = new URL(reqUrl); } catch { return route.continue(); }
      if (u.origin !== url && !reqUrl.startsWith('data:') && !reqUrl.startsWith('blob:')) {
        return route.fulfill({ status: 204, body: '' });
      }
      if (onChunk && u.origin === url && u.pathname.includes('RbacMatrixModal')) {
        const handled = await onChunk(route, u);
        if (handled) return;
      }
      return route.continue();
    });
    page.on('pageerror', (err) => report.page_errors.push(err.message));
    page.on('response', (resp) => {
      const respUrl = resp.url();
      if (respUrl.includes('/v1/organizations/') && respUrl.includes('/switch')) {
        report.api_events.push({ path: new URL(respUrl).pathname, status: resp.status() });
      }
      if (respUrl.includes('/v1/auth/logout')) {
        report.api_events.push({ path: new URL(respUrl).pathname, status: resp.status() });
      }
      if (respUrl.startsWith(url) && (resp.status() === 401 || resp.status() === 403) && !respUrl.includes('/v1/auth/logout')) {
        const requestPath = new URL(respUrl).pathname;
        report.unauthorized_requests.push({
          path: requestPath,
          status: resp.status(),
          expected_fail_closed_org_transition:
            requestPath === '/v1/chat/sessions' && resp.status() === 403 && isOrgSwitchPending(),
        });
      }
    });
  };

  const seedTokens = async (context, loginData, orgId, wsId) => {
    await context.addInitScript(({ tok, refTok, usr, oid, wid }) => {
      if (sessionStorage.getItem('__pb3_scope_seed')) return;
      sessionStorage.setItem('__pb3_scope_seed', '1');
      localStorage.setItem('ctl_token', tok);
      if (refTok) localStorage.setItem('ctl_refresh_token', refTok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('context_layer_active_org_id', oid);
      if (wid) localStorage.setItem('context_layer_active_ws_id', wid);
    }, {
      tok: loginData.access_token || loginData.token,
      refTok: loginData.refresh_token || null,
      usr: loginData.user,
      oid: orgId,
      wid: wsId,
    });
  };

  try {
    // -------------------------------------------------------------------------
    // FLOW 1 & 2: Org switch while pending AND while already rendered
    // -------------------------------------------------------------------------
    const login1 = await apiLogin(EMAIL, PASSWORD);
    const startOrgId = login1.user?.organization_id || ORG_A_ID;
    const isStartA = startOrgId === ORG_A_ID;
    const startOrgName = isStartA ? ORG_A_NAME : ORG_B_NAME;
    const targetOrgId = isStartA ? ORG_B_ID : ORG_A_ID;
    const targetOrgName = isStartA ? ORG_B_NAME : ORG_A_NAME;

    let flow1ChunkHttpRequests = 0;
    let orgSwitchPending = false;
    let releaseFlow1;
    const holdFlow1 = new Promise((r) => { releaseFlow1 = r; });

    const ctx1 = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const p1 = await ctx1.newPage();
    await attachCommon(ctx1, p1, async (route) => {
      flow1ChunkHttpRequests += 1;
      if (flow1ChunkHttpRequests === 1) {
        await holdFlow1;
        await route.continue();
        return true;
      }
      return false;
    }, () => orgSwitchPending);
    await seedTokens(ctx1, login1, startOrgId, isStartA ? 'ws-alpha' : 'ws-beta');
    await p1.goto(`${url}/`, { waitUntil: 'networkidle' });
    await p1.waitForSelector('header.global-top-bar', { timeout: 15000 });
    await p1.getByText(startOrgName, { exact: false }).first().waitFor({ state: 'visible', timeout: 10000 });

    // Open RBAC Matrix -> chunk #1 held in flight
    await p1.locator('button[aria-label="User profile menu"]').click();
    await p1.locator('button', { hasText: 'RBAC Matrix' }).first().click();
    await p1.locator('[data-testid="lazy-modal-loading"][aria-busy="true"]').waitFor({ state: 'visible', timeout: 3000 });
    await shot(p1, '01_pending_before_org_switch.png');

    // Trigger real org switch (calls handleSwitchOrganization -> POST /v1/organizations/{target}/switch)
    const switchRespPromise = p1.waitForResponse(
      (r) => r.url().includes(`/v1/organizations/${targetOrgId}/switch`) && r.request().method() === 'POST',
      { timeout: 10000 }
    );
    orgSwitchPending = true;
    await triggerOrgSwitchViaDom(p1, targetOrgName);
    const switchResp = await switchRespPromise;
    await p1.waitForTimeout(500);
    orgSwitchPending = false;

    const loadingAfterSwitch = await p1.locator('[data-testid="lazy-modal-loading"]').count();
    const requestsBeforeRelease = flow1ChunkHttpRequests;
    // Release the held import from old org!
    releaseFlow1();
    await p1.waitForTimeout(600);
    const bodyAfterRelease = await p1.innerText('body');
    const staleAfterRelease = /Enterprise RBAC & Policy Permissions Matrix/i.test(bodyAfterRelease);
    await shot(p1, '02_after_org_switch_pending_released.png');

    report.details.flow1_org_switch_pending = {
      from_org: startOrgName,
      to_org: targetOrgName,
      switch_http_status: switchResp.status(),
      loading_visible_after_switch: loadingAfterSwitch > 0,
      chunk_http_requests_before_release: requestsBeforeRelease,
      chunk_http_requests_after_release: flow1ChunkHttpRequests,
      stale_modal_visible_after_release: staleAfterRelease,
    };
    report.checks.org_switch_pending_closes_without_reload =
      switchResp.status() === 200 &&
      loadingAfterSwitch === 0 &&
      requestsBeforeRelease === 1 &&
      flow1ChunkHttpRequests === 1 &&
      !staleAfterRelease;

    // Explicit authorized reopen under targetOrg
    await p1.locator('button[aria-label="User profile menu"]').click();
    await p1.locator('button', { hasText: 'RBAC Matrix' }).first().click();
    await p1.getByText('Enterprise RBAC & Policy Permissions Matrix', { exact: false }).first().waitFor({ state: 'visible', timeout: 8000 });
    const explicitlyReopenedUnderTargetOrg = /Enterprise RBAC & Policy Permissions Matrix/i.test(await p1.innerText('body'));
    await shot(p1, '03_reopened_under_target_org.png');
    report.details.flow1_org_switch_pending.explicit_reopen_visible_under_target_org = explicitlyReopenedUnderTargetOrg;
    report.details.flow1_org_switch_pending.chunk_http_requests_after_explicit_reopen = flow1ChunkHttpRequests;
    report.checks.org_switch_explicit_reopen_works = switchResp.status() === 200 && explicitlyReopenedUnderTargetOrg;

    // Flow 2: Org switch while modal is ALREADY RENDERED -> closes immediately & stays closed
    const switchBackPromise = p1.waitForResponse(
      (r) => r.url().includes(`/v1/organizations/${startOrgId}/switch`) && r.request().method() === 'POST',
      { timeout: 10000 }
    );
    orgSwitchPending = true;
    await triggerOrgSwitchViaDom(p1, startOrgName);
    const switchBackResp = await switchBackPromise;
    await p1.waitForTimeout(600);
    orgSwitchPending = false;
    const renderedAfterSwitchBack = /Enterprise RBAC & Policy Permissions Matrix/i.test(await p1.innerText('body'));
    await shot(p1, '04_closed_after_org_switch_when_rendered.png');
    report.details.flow2_org_switch_rendered = {
      switch_back_http_status: switchBackResp.status(),
      modal_still_rendered: renderedAfterSwitchBack,
      chunk_http_requests_total: flow1ChunkHttpRequests,
    };
    report.checks.org_switch_rendered_closes_and_stays_closed =
      switchBackResp.status() === 200 &&
      !renderedAfterSwitchBack &&
      flow1ChunkHttpRequests === 1;
    await ctx1.close();

    // -------------------------------------------------------------------------
    // FLOW 3: Real Sign Out while lazy modal import is pending + reload + relogin
    // -------------------------------------------------------------------------
    const login2 = await apiLogin(EMAIL, PASSWORD);
    const org2Id = login2.user?.organization_id || startOrgId;
    const org2Ws = org2Id === ORG_A_ID ? 'ws-alpha' : 'ws-beta';

    let flow3ChunkCalls = 0;
    let releaseFlow3;
    const holdFlow3 = new Promise((r) => { releaseFlow3 = r; });

    const ctx3 = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const p3 = await ctx3.newPage();
    await attachCommon(ctx3, p3, async (route) => {
      flow3ChunkCalls += 1;
      if (flow3ChunkCalls === 1) {
        await holdFlow3;
        await route.continue();
        return true;
      }
      return false;
    });
    await seedTokens(ctx3, login2, org2Id, org2Ws);
    await p3.goto(`${url}/`, { waitUntil: 'networkidle' });
    await p3.waitForSelector('header.global-top-bar', { timeout: 15000 });

    await p3.locator('button[aria-label="User profile menu"]').click();
    await p3.locator('button', { hasText: 'RBAC Matrix' }).first().click();
    await p3.locator('[data-testid="lazy-modal-loading"][aria-busy="true"]').waitFor({ state: 'visible', timeout: 3000 });

    // Real Sign Out button (calls closeScopeBoundModals + authLogout -> POST /v1/auth/logout + localStorage remove)
    const logoutRespPromise = p3.waitForResponse(
      (r) => r.url().includes('/v1/auth/logout'),
      { timeout: 10000 }
    ).catch(() => null);
    await triggerSignOutViaDom(p3);
    const logoutResp = await logoutRespPromise;
    await p3.locator('text=/Sign in|Continue with Google/i').first().waitFor({ state: 'visible', timeout: 8000 });

    const tokensAfterLogout = await p3.evaluate(() => ({
      access: localStorage.getItem('ctl_token'),
      refresh: localStorage.getItem('ctl_refresh_token'),
    }));

    // Release delayed import after logout
    releaseFlow3();
    await p3.waitForTimeout(600);
    const staleAfterLogout = /Enterprise RBAC & Policy Permissions Matrix/i.test(await p3.innerText('body'));
    await shot(p3, '05_after_real_logout_released.png');

    // Reload -> must stay logged out
    await p3.reload({ waitUntil: 'networkidle' });
    await p3.waitForTimeout(400);
    const stayedLoggedOutAfterReload = (await p3.locator('text=/Sign in|Continue with Google/i').count()) > 0;

    // Fresh login -> modal must NOT auto-reopen
    const login3 = await apiLogin(EMAIL, PASSWORD);
    await p3.evaluate(({ tok, refTok, usr, oid, wid }) => {
      localStorage.setItem('ctl_token', tok);
      if (refTok) localStorage.setItem('ctl_refresh_token', refTok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('context_layer_active_org_id', oid);
      localStorage.setItem('context_layer_active_ws_id', wid);
    }, {
      tok: login3.access_token || login3.token,
      refTok: login3.refresh_token || null,
      usr: login3.user,
      oid: login3.user?.organization_id || org2Id,
      wid: org2Ws,
    });
    await p3.goto(`${url}/`, { waitUntil: 'networkidle' });
    await p3.waitForSelector('header.global-top-bar', { timeout: 15000 });
    await p3.waitForTimeout(500);
    const autoReopenedAfterRelogin = /Enterprise RBAC & Policy Permissions Matrix/i.test(await p3.innerText('body'));
    const callsAfterRelogin = flow3ChunkCalls;

    // Explicit reopen after login works cleanly
    await p3.locator('button[aria-label="User profile menu"]').click();
    await p3.locator('button', { hasText: 'RBAC Matrix' }).first().click();
    await p3.getByText('Enterprise RBAC & Policy Permissions Matrix', { exact: false }).first().waitFor({ state: 'visible', timeout: 8000 });
    await shot(p3, '06_after_relogin_explicit_open.png');

    report.details.flow3_real_logout_pending = {
      logout_http_status: logoutResp ? logoutResp.status() : null,
      access_token_cleared: tokensAfterLogout.access === null,
      refresh_token_cleared: tokensAfterLogout.refresh === null,
      stale_after_logout_release: staleAfterLogout,
      stayed_logged_out_after_reload: stayedLoggedOutAfterReload,
      auto_reopened_after_relogin: autoReopenedAfterRelogin,
      chunk_calls_after_relogin_before_click: callsAfterRelogin,
      chunk_calls_after_explicit_open: flow3ChunkCalls,
    };
    report.checks.real_logout_clears_tokens_and_prevents_reopen =
      tokensAfterLogout.access === null &&
      tokensAfterLogout.refresh === null &&
      !staleAfterLogout &&
      stayedLoggedOutAfterReload &&
      !autoReopenedAfterRelogin &&
      callsAfterRelogin === 1 &&
      flow3ChunkCalls === 2;
    await ctx3.close();

    // -------------------------------------------------------------------------
    // FLOW 4: Retry recovery within unchanged scope
    // -------------------------------------------------------------------------
    let flow4ChunkCalls = 0;
    const ctx4 = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const p4 = await ctx4.newPage();
    await attachCommon(ctx4, p4, async (route) => {
      flow4ChunkCalls += 1;
      if (flow4ChunkCalls === 1) {
        await new Promise((r) => setTimeout(r, 400));
        await route.abort('failed');
        return true;
      }
      return false;
    });
    await seedTokens(ctx4, login3, login3.user?.organization_id || org2Id, org2Ws);
    await p4.goto(`${url}/`, { waitUntil: 'networkidle' });
    await p4.waitForSelector('header.global-top-bar', { timeout: 15000 });
    await p4.locator('button[aria-label="User profile menu"]').click();
    await p4.locator('button', { hasText: 'RBAC Matrix' }).first().click();
    await p4.locator('[data-testid="lazy-modal-loading"][aria-busy="true"]').waitFor({ state: 'visible', timeout: 3000 });
    await p4.locator('[data-testid="lazy-modal-error"][role="alertdialog"]').waitFor({ state: 'visible', timeout: 5000 });
    await p4.locator('[data-testid="lazy-modal-retry"]').click();
    await p4.getByText('Enterprise RBAC & Policy Permissions Matrix', { exact: false }).first().waitFor({ state: 'visible', timeout: 8000 });
    await shot(p4, '07_retry_recovered_same_scope.png');
    report.checks.retry_within_unchanged_scope_works = flow4ChunkCalls === 2;
    await ctx4.close();

    report.checks.zero_page_errors = report.page_errors.length === 0;
    const expectedTransition403s = report.unauthorized_requests.filter((r) => r.expected_fail_closed_org_transition);
    const unexpectedAuthorizationFailures = report.unauthorized_requests.filter((r) => !r.expected_fail_closed_org_transition);
    report.details.expected_fail_closed_org_switch_403_count = expectedTransition403s.length;
    report.details.unexpected_authorization_failure_count = unexpectedAuthorizationFailures.length;
    report.checks.zero_unexpected_authorization_failures = unexpectedAuthorizationFailures.length === 0;
    report.passed = Object.values(report.checks).every(Boolean);

    fs.writeFileSync(path.join(OUT_DIR, 'modal_scope_browser_report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({
      passed: report.passed,
      checks: report.checks,
      page_errors: report.page_errors,
      unauthorized_requests: report.unauthorized_requests,
      expected_fail_closed_org_switch_403_count: expectedTransition403s.length,
      unexpected_authorization_failure_count: unexpectedAuthorizationFailures.length,
      api_events: report.api_events,
      screenshots: report.screenshots,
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
