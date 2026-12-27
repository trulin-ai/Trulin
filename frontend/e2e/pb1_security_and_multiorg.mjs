/**
 * Durable authenticated Chrome E2E regression for Performance Batch 1:
 * - PB1-F01: Synchronous auth transition boundary + real UI Sign Out + late 200/401/403/404
 * - PB1-F02: Deterministic catalog revalidation after completion (strictly asserts click & delta)
 * - PB1-F03: Real multi-organization UI switch with Org A & Org B sentinels + late delivery
 *
 * Uses a test-only window.fetch deferred wrapper via addInitScript so held responses are
 * guaranteed to resolve into real App.jsx continuations. Production safeguards stay intact.
 * Zero credentials/tokens are written to the report JSON.
 */

import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PB1_PLAYWRIGHT_PATH || 'B:/Trulin/frontend/node_modules/@playwright/test');

const FRONTEND_URL = process.env.TRULIN_E2E_FRONTEND_URL;
const API_URL = process.env.TRULIN_E2E_API_URL;
const EMAIL = process.env.PB1_E2E_EMAIL;
const PASSWORD = process.env.PB1_E2E_PASSWORD;
const ORG_A_ID = process.env.PB1_E2E_ORG_A_ID;
const ORG_A_NAME = process.env.PB1_E2E_ORG_A_NAME;
const ORG_B_ID = process.env.PB1_E2E_ORG_B_ID;
const ORG_B_NAME = process.env.PB1_E2E_ORG_B_NAME;
const WS_A1 = process.env.PB1_E2E_WS_A1;
const WS_A2 = process.env.PB1_E2E_WS_A2 || '';
const OUT_DIR = process.env.PB1_BROWSER_OUT_DIR || 'verify-artifacts/pb1-browser';
const SOURCE_FINGERPRINT = process.env.PB1_SOURCE_FINGERPRINT || 'unknown';

if (!FRONTEND_URL || !API_URL || !EMAIL || !PASSWORD || !ORG_A_ID || !ORG_B_ID || !ORG_A_NAME || !ORG_B_NAME) {
  throw new Error('Missing required PB1 multi-org E2E environment variables.');
}
fs.mkdirSync(OUT_DIR, { recursive: true });

async function apiLogin(email, password, targetOrgId = null) {
  const r = await fetch(`${API_URL}/v1/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
  if (!r.ok) throw new Error(`Login HTTP ${r.status}`);
  const data = await r.json();
  if (targetOrgId && data.user?.organization_id !== targetOrgId) {
    const sw = await fetch(`${API_URL}/v1/organizations/${targetOrgId}/switch`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${data.access_token || data.token}`,
      },
      body: JSON.stringify({}),
    });
    if (!sw.ok) throw new Error(`Org switch HTTP ${sw.status}`);
    const swData = await sw.json();
    return {
      ...data,
      access_token: swData.access_token || swData.token || data.access_token,
      user: swData.user || data.user,
      organization: swData.organization || data.organization,
    };
  }
  return data;
}

async function installHarness(page) {
  await page.addInitScript(() => {
    const origFetch = window.fetch.bind(window);
    window.__pb1Events = [];
    window.__pb1Pending = [];
    window.__pb1HoldMatchers = [];
    window.__pb1JsonPending = [];
    window.__pb1JsonHoldMatchers = [];
    window.__pb1CatalogHits = 0;
    window.__pb1CatalogInFlight = 0;
    window.__pb1CatalogCompleted = 0;

    window.__pb1InstallHold = (id, urlSubstr, opts = {}) => {
      window.__pb1HoldMatchers.push({ id, urlSubstr, persistent: Boolean(opts.persistent) });
    };
    window.__pb1InstallJsonHold = (id, urlSubstr) => {
      window.__pb1JsonHoldMatchers.push({ id, urlSubstr });
    };
    window.__pb1ClearHolds = () => {
      window.__pb1HoldMatchers = [];
      window.__pb1JsonHoldMatchers = [];
    };
    window.__pb1ResolveHeldJson = (id, bodyObj) => {
      const idx = window.__pb1JsonPending.findIndex((p) => p.id === id);
      if (idx === -1) return false;
      const item = window.__pb1JsonPending.splice(idx, 1)[0];
      window.__pb1Events.push({
        event: 'deferred_json_resolved',
        id,
        url: item.url,
        t: Date.now(),
      });
      item.resolve(bodyObj);
      return true;
    };
    window.__pb1ResolveHeld = (id, status, bodyObj, headers = {}) => {
      let idx = -1;
      for (let i = window.__pb1Pending.length - 1; i >= 0; i -= 1) {
        if (window.__pb1Pending[i].id === id && !window.__pb1Pending[i].aborted) {
          idx = i;
          break;
        }
      }
      if (idx === -1) {
        idx = window.__pb1Pending.findIndex((p) => p.id === id);
      }
      if (idx === -1) return false;
      const item = window.__pb1Pending.splice(idx, 1)[0];
      window.__pb1Events.push({
        event: 'deferred_resolved',
        id,
        url: item.url,
        status,
        signal_aborted_at_resolve: item.aborted,
        t: Date.now(),
      });
      const resp = new Response(JSON.stringify(bodyObj), {
        status,
        headers: { 'Content-Type': 'application/json', 'Cache-Control': 'private, no-store', ...headers },
      });
      item.resolve(resp);
      return true;
    };

    window.fetch = (input, init = {}) => {
      const url = typeof input === 'string' ? input : (input?.url || '');
      let pathname = url;
      try {
        const u = new URL(url, window.location.origin);
        pathname = u.pathname + u.search;
      } catch {}

      const isCatalog = pathname.startsWith('/v1/sources/catalog');
      if (isCatalog) {
        window.__pb1CatalogHits += 1;
        window.__pb1CatalogInFlight += 1;
      }

      const matcherIdx = window.__pb1HoldMatchers.findIndex((m) => pathname.includes(m.urlSubstr));
      if (matcherIdx !== -1) {
        const matcher = window.__pb1HoldMatchers[matcherIdx].persistent
          ? window.__pb1HoldMatchers[matcherIdx]
          : window.__pb1HoldMatchers.splice(matcherIdx, 1)[0];
        const entry = { id: matcher.id, url: pathname, aborted: Boolean(init?.signal?.aborted), resolve: null };
        if (init?.signal) {
          init.signal.addEventListener('abort', () => { entry.aborted = true; });
        }
        window.__pb1Events.push({ event: 'request_started_held', id: matcher.id, url: pathname, t: Date.now() });
        return new Promise((resolve) => {
          entry.resolve = (resp) => {
            if (isCatalog) {
              window.__pb1CatalogInFlight = Math.max(0, window.__pb1CatalogInFlight - 1);
              window.__pb1CatalogCompleted += 1;
            }
            resolve(resp);
          };
          window.__pb1Pending.push(entry);
        });
      }

      const jsonMatcherIdx = window.__pb1JsonHoldMatchers.findIndex((m) => pathname.includes(m.urlSubstr));
      if (jsonMatcherIdx !== -1) {
        const jm = window.__pb1JsonHoldMatchers.splice(jsonMatcherIdx, 1)[0];
        window.__pb1Events.push({ event: 'json_parse_held_registered', id: jm.id, url: pathname, t: Date.now() });
        const fakeResp = {
          ok: true,
          status: 200,
          headers: new Headers({ 'Content-Type': 'application/json', 'Cache-Control': 'private, no-store' }),
          json: () =>
            new Promise((resolve) => {
              window.__pb1Events.push({ event: 'json_parse_started_pending', id: jm.id, url: pathname, t: Date.now() });
              window.__pb1JsonPending.push({ id: jm.id, url: pathname, resolve });
            }),
          text: () => Promise.resolve('{}'),
          clone: () => fakeResp,
        };
        return Promise.resolve(fakeResp).finally(() => {
          if (isCatalog) {
            window.__pb1CatalogInFlight = Math.max(0, window.__pb1CatalogInFlight - 1);
            window.__pb1CatalogCompleted += 1;
          }
        });
      }

      return origFetch(input, init).finally(() => {
        if (isCatalog) {
          window.__pb1CatalogInFlight = Math.max(0, window.__pb1CatalogInFlight - 1);
          window.__pb1CatalogCompleted += 1;
        }
      });
    };
  });
}

async function run() {
  const report = {
    timestamp_utc: new Date().toISOString(),
    source_fingerprint: SOURCE_FINGERPRINT,
    frontend_url: FRONTEND_URL,
    scenarios: {},
    page_errors: [],
    console_errors_unexpected: [],
    http_5xx: [],
  };

  const browser = await chromium.launch({
    executablePath: fs.existsSync('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe')
      ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
      : undefined,
    headless: true,
  });

  try {
    const auth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const token = auth.access_token || auth.token;
    const orgsCount = (auth.organizations || []).length;
    if (orgsCount < 2) {
      throw new Error(`Expected >= 2 organizations for PB1-F03 multi-org test, got ${orgsCount}`);
    }

    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    await installHarness(page);

    page.on('pageerror', (e) => {
      console.log('[PB1:pageerror]', e.message);
      report.page_errors.push(e.message.slice(0, 200));
    });
    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const t = msg.text();
        if (!t.includes('fonts.g') && !t.includes('dicebear') && !t.includes('iconify') && !t.includes('favicon') && !t.includes('401') && !t.includes('403') && !t.includes('404')) {
          console.log('[PB1:console.error]', t.slice(0, 200));
          report.console_errors_unexpected.push(t.slice(0, 200));
        }
      }
    });
    page.on('requestfailed', (req) => {
      const p = new URL(req.url()).pathname;
      if (p.includes('/workspaces') || p.includes('/switch') || p.includes('/auth/')) {
        console.log('[PB1:reqfailed]', p, req.failure()?.errorText || 'unknown');
      }
    });
    page.on('response', (res) => {
      const p = new URL(res.url()).pathname;
      if (p.includes('/workspaces') || p.includes('/switch')) {
        console.log('[PB1:net]', reqLabel(res), p, res.status());
      }
      if (res.status() === 401) {
        console.log('[PB1:http401]', p);
      }
      if (res.status() >= 500) {
        console.log('[PB1:http5xx]', p, res.status());
        report.http_5xx.push({ path: p, status: res.status() });
      }
    });
    function reqLabel(res) { return res.request().method(); }

    async function clickWorkspaceSwitch(targetLabel) {
      const currentWsBtn = page.locator('button[title^="Active Workspace:"]').first();
      await currentWsBtn.click();
      const opt = page.locator(`button:has-text("${targetLabel}"), div[role="menuitem"]:has-text("${targetLabel}")`).first();
      try {
        await opt.waitFor({ state: 'visible', timeout: 5000 });
        await opt.click();
        return true;
      } catch {
        // Retry once in case a previous dropdown click toggled it closed.
        await currentWsBtn.click();
        try {
          await opt.waitFor({ state: 'visible', timeout: 3000 });
          await opt.click();
          return true;
        } catch {
          return false;
        }
      }
    }

    async function clickOrgSwitch(targetOrgName) {
      // Open left org switcher matching active org title prefix or text.
      const orgBtn = page.locator('button[title^="PB1 "]').first();
      if ((await orgBtn.count()) > 0) {
        await orgBtn.click();
      } else {
        const textBtn = page.locator('button').filter({ hasText: /PB1 / }).first();
        await textBtn.click();
      }
      await page.waitForTimeout(300);
      const target = page.locator(`button:has-text("${targetOrgName}"), div[role="menuitem"]:has-text("${targetOrgName}")`).first();
      const ok = (await target.count()) > 0;
      if (!ok) return false;
      await target.click();
      return true;
    }

    // --- 1. Org A initial load (positive control) ---
    console.log('[PB1] Scenario 1: Org A initial load');
    await page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await page.evaluate(
      ({ tok, usr, orgs, orgId, wsId }) => {
        localStorage.setItem('ctl_token', tok);
        localStorage.setItem('ctl_user', JSON.stringify(usr));
        localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
        localStorage.setItem('context_layer_active_org_id', orgId);
        localStorage.setItem('trulin_active_workspace_id', wsId);
        window.trulinWorkspaceId = wsId;
      },
      { tok: token, usr: auth.user, orgs: auth.organizations, orgId: ORG_A_ID, wsId: WS_A1 }
    );
    await page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await page.locator('button[title^="Active Workspace:"]').first().waitFor({ state: 'visible', timeout: 15000 });
    await page.locator('button[title="Documents"], nav button:has-text("Documents")').first().click();
    await page.getByText('PB1_ORG_A_DOC_SENTINEL').first().waitFor({ state: 'visible', timeout: 15000 }).catch(() => {});
    const orgADom = await page.evaluate(() => document.body.innerText);
    await page.screenshot({ path: path.join(OUT_DIR, '01_org_a_loaded.png') });
    report.scenarios.org_a_initial_load = {
      passed: orgADom.includes('PB1_ORG_A_DOC_SENTINEL') && !orgADom.includes('PB1_ORG_B_DOC_SENTINEL'),
      shows_org_a_sentinel: orgADom.includes('PB1_ORG_A_DOC_SENTINEL'),
      leaked_org_b_sentinel: orgADom.includes('PB1_ORG_B_DOC_SENTINEL'),
    };

    // --- 2. PB1-F02: Deterministic catalog revalidation AFTER previous request completed ---
    console.log('[PB1] Scenario 2: PB1-F02 catalog revalidation');
    await page.locator('button[title="Dashboard"], nav button:has-text("Dashboard")').first().click();
    await page.waitForTimeout(800);
    const preState = await page.evaluate(() => ({
      hits: window.__pb1CatalogHits,
      inFlight: window.__pb1CatalogInFlight,
      completed: window.__pb1CatalogCompleted,
    }));
    const switchedToBeta = await clickWorkspaceSwitch('Beta Engineering');
    if (!switchedToBeta) {
      throw new Error('PB1-F02 setup error: could not click Beta Engineering workspace option.');
    }
    await page.waitForTimeout(1800);
    const postBetaState = await page.evaluate(() => ({
      hits: window.__pb1CatalogHits,
      inFlight: window.__pb1CatalogInFlight,
      completed: window.__pb1CatalogCompleted,
    }));
    const switchedBackAlpha = await clickWorkspaceSwitch('Alpha Policy');
    if (!switchedBackAlpha) {
      throw new Error('PB1-F02 setup error: could not click Alpha Policy workspace option.');
    }
    await page.waitForTimeout(1800);
    const postAlphaState = await page.evaluate(() => ({
      hits: window.__pb1CatalogHits,
      inFlight: window.__pb1CatalogInFlight,
      completed: window.__pb1CatalogCompleted,
    }));
    report.scenarios.pb1_f02_catalog_revalidation_after_completion = {
      passed:
        switchedToBeta &&
        switchedBackAlpha &&
        preState.inFlight === 0 &&
        postBetaState.hits > preState.hits &&
        postBetaState.completed > preState.completed &&
        postAlphaState.hits > postBetaState.hits,
      pre: preState,
      after_beta: postBetaState,
      after_alpha: postAlphaState,
    };

    // --- 3. PB1-F03: Real multi-organization UI switch (Org A -> Org B) + late 200 & late 401/403 ---
    console.log('[PB1] Scenario 3: PB1-F03 multi-org UI switch');
    await page.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('org_a_late_cat_200', '/v1/sources/catalog');
      window.__pb1InstallHold('org_a_late_doc_200', '/v1/documents?organization_id=');
      window.__pb1InstallHold('org_a_late_audit_200', '/v1/audit/logs');
      window.__pb1InstallHold('org_a_late_audit_401', '/v1/audit/logs');
    });
    // Trigger fresh Org A in-flight requests via Alpha -> Beta switch inside Org A
    await clickWorkspaceSwitch('Beta Engineering');
    await page.waitForTimeout(500);
    // Navigate briefly to Audit / trigger a second audit hold capture if needed
    const pendingInOrgA = await page.evaluate(() => window.__pb1Pending.map((p) => p.id));

    // Also hold one stale 404 catalog denial from Org A during Org B switch (B1/A2 coverage).
    await page.evaluate(() => {
      window.__pb1InstallHold('org_a_late_cat_404', '/v1/sources/catalog');
    });
    await page.evaluate(() => {
      window.__pb1InstallHold('org_a_late_sources_403', '/v1/sources?');
    });
    // Switch back to Alpha to capture org_a_late_sources_403 if not yet captured
    await clickWorkspaceSwitch('Alpha Policy');
    await page.waitForTimeout(450);
    const pendingBeforeOrgB = await page.evaluate(() => window.__pb1Pending.map((p) => p.id));

    // Perform REAL UI ORGANIZATION SWITCH from Org A to Org B!
    const switchedToOrgB = await clickOrgSwitch(ORG_B_NAME);
    if (!switchedToOrgB) {
      throw new Error(`PB1-F03 setup error: could not switch to ${ORG_B_NAME} via UI dropdown.`);
    }
    await page.waitForTimeout(2500);

    // Check positive control: Org B loaded in UI
    await page.locator('button[title="Documents"], nav button:has-text("Documents")').first().click();
    await page.waitForTimeout(1500);
    const orgBDomBefore = await page.evaluate(() => document.body.innerText);

    // Deliberately deliver late Org A 200 & 401/403 responses with distinct stale sentinels directly into App.jsx!
    const catDelivered = await page.evaluate(() =>
      window.__pb1ResolveHeld('org_a_late_cat_200', 200, {
        connectors: [{ id: 'stale-org-a-cat', name: 'STALE_ORG_A_CATALOG_999', description: 'LEAK', category: 'crm', category_label: 'CRM', live_supported: true }],
        categories: [],
      })
    );
    const docDelivered = await page.evaluate(() =>
      window.__pb1ResolveHeld('org_a_late_doc_200', 200, [{ id: 'stale-org-a-doc', title: 'STALE_ORG_A_DOC_999', status: 'active' }])
    );
    const audDelivered = await page.evaluate(() =>
      window.__pb1ResolveHeld('org_a_late_audit_200', 200, {
        total: 1, limit: 100, offset: 0,
        logs: [{ id: 'stale-aud', audit_id: 'STALE_ORG_A_AUDIT_999', actor_id: 'old', actor_role: 'admin', decision_prompt: 'STALE_ORG_A_AUDIT_999', verdict: 'ALLOW', risk_level: 'LOW', audit_token: 'old', execution_ms: 1, created_at: new Date().toISOString() }],
      })
    );
    const aud401Delivered = await page.evaluate(() =>
      window.__pb1ResolveHeld('org_a_late_audit_401', 401, { detail: 'STALE_ORG_A_SESSION_401' })
    );
    const src403Delivered = await page.evaluate(() =>
      window.__pb1ResolveHeld('org_a_late_sources_403', 403, { detail: 'STALE_ORG_A_FORBIDDEN_403' })
    );
    const cat404Delivered = await page.evaluate(() =>
      window.__pb1ResolveHeld('org_a_late_cat_404', 404, { detail: 'STALE_ORG_A_CATALOG_404' })
    );
    await page.waitForTimeout(600);
    const orgBDomAfter = await page.evaluate(() => document.body.innerText);
    const orgBTokenPreserved = await page.evaluate(() => Boolean(localStorage.getItem('ctl_token')));
    await page.screenshot({ path: path.join(OUT_DIR, '02_org_b_after_late_org_a.png') });

    // Also switch back to Org A via actual UI Org Switcher and verify fresh retrieval!
    const hitsBeforeReturnA = await page.evaluate(() => window.__pb1CatalogHits);
    const returnedToOrgA = await clickOrgSwitch(ORG_A_NAME);
    if (!returnedToOrgA) {
      throw new Error(`PB1-F03 setup error: could not switch back to ${ORG_A_NAME} via UI dropdown.`);
    }
    await page.waitForTimeout(2500);
    const orgAReturnDom = await page.evaluate(() => document.body.innerText);
    const hitsAfterReturnA = await page.evaluate(() => window.__pb1CatalogHits);
    await page.screenshot({ path: path.join(OUT_DIR, '03_returned_org_a.png') });

    report.scenarios.pb1_f03_real_multiorg_ui_isolation = {
      passed:
        switchedToOrgB &&
        returnedToOrgA &&
        orgBDomBefore.includes('PB1_ORG_B_DOC_SENTINEL') &&
        !orgBDomBefore.includes('PB1_ORG_A_DOC_SENTINEL') &&
        catDelivered &&
        docDelivered &&
        audDelivered &&
        (aud401Delivered || src403Delivered) &&
        orgBTokenPreserved &&
        !orgBDomAfter.includes('Sign in to Trulin') &&
        !orgBDomAfter.includes('STALE_ORG_A_CATALOG_999') &&
        !orgBDomAfter.includes('STALE_ORG_A_DOC_999') &&
        !orgBDomAfter.includes('STALE_ORG_A_AUDIT_999') &&
        !orgBDomAfter.includes('STALE_ORG_A_FORBIDDEN_403') &&
        orgBDomAfter.includes('PB1_ORG_B_DOC_SENTINEL') &&
        orgAReturnDom.includes('PB1_ORG_A_DOC_SENTINEL') &&
        !orgAReturnDom.includes('PB1_ORG_B_DOC_SENTINEL') &&
        hitsAfterReturnA > hitsBeforeReturnA,
      seeded_orgs_count: orgsCount,
      pending_captured_in_org_a: pendingInOrgA,
      pending_before_org_b: pendingBeforeOrgB,
      switched_to_org_b: switchedToOrgB,
      org_b_positive_control: orgBDomBefore.includes('PB1_ORG_B_DOC_SENTINEL'),
      delivered_late_cat: catDelivered,
      delivered_late_doc: docDelivered,
      delivered_late_audit: audDelivered,
      delivered_late_audit_401: aud401Delivered,
      delivered_late_sources_403: src403Delivered,
      delivered_late_cat_404: cat404Delivered,
      org_b_token_preserved: orgBTokenPreserved,
      org_a_stale_reappeared:
        orgBDomAfter.includes('STALE_ORG_A_CATALOG_999') ||
        orgBDomAfter.includes('STALE_ORG_A_DOC_999') ||
        orgBDomAfter.includes('STALE_ORG_A_AUDIT_999') ||
        orgBDomAfter.includes('STALE_ORG_A_FORBIDDEN_403'),
      returned_to_org_a: returnedToOrgA,
      org_a_positive_after_return: orgAReturnDom.includes('PB1_ORG_A_DOC_SENTINEL'),
      hits_before_return: hitsBeforeReturnA,
      hits_after_return: hitsAfterReturnA,
    };

    // --- 4. PB1-F01: Same-user token replacement via BroadcastChannel + late 200 & 401 ---
    // IMPORTANT: trigger and hold in-flight requests under token1 BEFORE calling apiLogin()
    // so single-session replacement on the backend doesn't preempt the workspace switch.
    console.log('[PB1] Scenario 4: PB1-F01 token replacement');
    await page.evaluate(() => {
      window.__pb1InstallHold('tok_late_cat_200', '/v1/sources/catalog');
      window.__pb1InstallHold('tok_late_audit_401', '/v1/audit/logs');
    });
    await clickWorkspaceSwitch('Beta Engineering');
    await page.waitForTimeout(600);
    const auth2 = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const token2 = auth2.access_token || auth2.token;
    await page.evaluate(({ newTok, usr, org }) => {
      localStorage.setItem('ctl_token', newTok);
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({ type: 'AUTH_LOGIN', payload: { token: newTok, user: usr, organization: org } });
      bc.close();
    }, { newTok: token2, usr: auth2.user, org: auth2.organization || null });
    await page.waitForTimeout(1000);
    const tCatDel = await page.evaluate(() =>
      window.__pb1ResolveHeld('tok_late_cat_200', 200, {
        connectors: [{ id: 'stale-tok', name: 'STALE_TOK_CATALOG_999', description: 'LEAK', category: 'crm', category_label: 'CRM', live_supported: true }],
        categories: [],
      })
    );
    const t401Del = await page.evaluate(() =>
      window.__pb1ResolveHeld('tok_late_audit_401', 401, { detail: 'SESSION_SUPERSEDED' })
    );
    await page.waitForTimeout(500);
    const tokDom = await page.evaluate(() => document.body.innerText);
    const tokPreserved = await page.evaluate((t2) => localStorage.getItem('ctl_token') === t2, token2);
    report.scenarios.pb1_f01_token_replacement_late_200_and_401 = {
      passed: tCatDel && t401Del && tokPreserved && !tokDom.includes('STALE_TOK_CATALOG_999') && !tokDom.includes('Sign in to Trulin'),
      delivered_200: tCatDel,
      delivered_401: t401Del,
      new_token_preserved: tokPreserved,
    };

    // --- 5. PB1-F01: Real cross-tab WORKSPACE_CHANGED via BroadcastChannel + late 200 & 403 ---
    console.log('[PB1] Scenario 5: PB1-F01 cross-tab WORKSPACE_CHANGED');
    await page.waitForFunction(() => {
      const btn = document.querySelector('button[title^="Active Workspace:"]');
      return btn && !btn.title.includes('Create Workspace');
    }, undefined, { timeout: 10000 }).catch(async (e) => {
      const t = await page.locator('button[title^="Active Workspace:"]').first().getAttribute('title').catch(() => 'none');
      const bodySnap = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' ').slice(0, 180));
      console.log('[PB1:sc5-fail-body]', bodySnap);
      console.log('[PB1:sc3-summary]', JSON.stringify(report.scenarios.pb1_f03_real_multiorg_ui_isolation));
      console.log('[PB1:sc4-summary]', JSON.stringify(report.scenarios.pb1_f01_token_replacement_late_200_and_401));
      await page.screenshot({ path: path.join(OUT_DIR, '99_sc5_fail.png') }).catch(() => {});
      throw new Error(`Scenario 5 wait-for-workspace failed (title=${t}): ${e.message}`);
    });
    console.log('[PB1] Scenario 5a: workspace ready');
    // Ensure we start on Alpha Policy inside Org A
    const wsTitleBeforeBc = await page.locator('button[title^="Active Workspace:"]').first().getAttribute('title');
    if (!(wsTitleBeforeBc || '').includes('Alpha Policy')) {
      const okAlpha = await clickWorkspaceSwitch('Alpha Policy');
      if (!okAlpha) throw new Error('PB1-F01 cross-tab setup: could not select Alpha Policy.');
      await page.waitForFunction(() => (document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title') || '').includes('Alpha Policy'), undefined, { timeout: 5000 });
    }
    await page.waitForTimeout(800);
    await page.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('bc_ws_late_doc_200', '/v1/documents?organization_id=');
      window.__pb1InstallHold('bc_ws_late_cat_200', '/v1/sources/catalog');
      window.__pb1InstallHold('bc_ws_late_audit_403', '/v1/audit/logs');
    });
    await page.locator('button[title="Documents"], nav button:has-text("Documents")').first().click();
    await page.waitForTimeout(200);
    // Start fresh held requests by switching to Beta Engineering, wait for holds, then BroadcastChannel switch to Alpha Policy!
    const startHoldSw = await clickWorkspaceSwitch('Beta Engineering');
    if (!startHoldSw) throw new Error('PB1-F01 cross-tab setup: could not trigger held Beta requests.');
    await page.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'bc_ws_late_doc_200') &&
        window.__pb1Pending.some((p) => p.id === 'bc_ws_late_cat_200') &&
        window.__pb1Pending.some((p) => p.id === 'bc_ws_late_audit_403'),
      undefined,
      { timeout: 8000 }
    ).catch(async (e) => {
      const pend = await page.evaluate(() => window.__pb1Pending.map((p) => `${p.id}:${p.url}`));
      throw new Error(`Scenario 5 hold capture failed (pending=${JSON.stringify(pend)}): ${e.message}`);
    });
    console.log('[PB1] Scenario 5b: all 3 holds captured');
    await page.evaluate(({ orgId, wsId }) => {
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({
        type: 'WORKSPACE_CHANGED',
        payload: { orgId, activeWorkspace: { id: wsId, name: 'Alpha Policy' } },
      });
      bc.close();
    }, { orgId: ORG_A_ID, wsId: WS_A1 });
    await page.waitForFunction(
      () => (document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title') || '').includes('Alpha Policy'),
      undefined,
      { timeout: 8000 }
    ).catch(async (e) => {
      const t = await page.locator('button[title^="Active Workspace:"]').first().getAttribute('title').catch(() => 'none');
      throw new Error(`Scenario 5 BC switch failed (title=${t}): ${e.message}`);
    });
    console.log('[PB1] Scenario 5c: BC switched to Alpha Policy');
    await page.getByText('PB1_ORG_A_DOC_SENTINEL').first().waitFor({ state: 'visible', timeout: 8000 }).catch(() => {});
    const bcDocDel = await page.evaluate(() =>
      window.__pb1ResolveHeld('bc_ws_late_doc_200', 200, [{ id: 'stale-bc-doc', title: 'STALE_BC_WS_DOC_999', status: 'active' }])
    );
    const bcCatDel = await page.evaluate(() =>
      window.__pb1ResolveHeld('bc_ws_late_cat_200', 200, {
        connectors: [{ id: 'stale-bc-cat', name: 'STALE_BC_WS_CAT_999', description: 'LEAK', category: 'crm', category_label: 'CRM', live_supported: true }],
        categories: [],
      })
    );
    const bc403Del = await page.evaluate(() =>
      window.__pb1ResolveHeld('bc_ws_late_audit_403', 403, { detail: 'STALE_BC_WS_403' })
    );
    await page.waitForTimeout(500);
    const bcDom = await page.evaluate(() => document.body.innerText);
    const bcTokPreserved = await page.evaluate(() => Boolean(localStorage.getItem('ctl_token')));
    await page.screenshot({ path: path.join(OUT_DIR, '05_after_crosstab_workspace_changed.png') });
    report.scenarios.pb1_f01_crosstab_workspace_changed = {
      passed:
        bcDocDel &&
        bcCatDel &&
        bc403Del &&
        bcTokPreserved &&
        !bcDom.includes('STALE_BC_WS_DOC_999') &&
        !bcDom.includes('STALE_BC_WS_CAT_999') &&
        !bcDom.includes('Sign in to Trulin') &&
        bcDom.includes('PB1_ORG_A_DOC_SENTINEL'),
      delivered_late_doc_200: bcDocDel,
      delivered_late_cat_200: bcCatDel,
      delivered_late_audit_403: bc403Del,
      token_preserved: bcTokPreserved,
      positive_control_org_a_doc: bcDom.includes('PB1_ORG_A_DOC_SENTINEL'),
    };

    // --- 6. PB1-F01: Real browser Back / Forward (popstate) + rapid A -> B -> A generation rejection ---
    console.log('[PB1] Scenario 6: PB1-F01 browser history popstate & A->B->A');
    // Ensure Alpha Policy on Documents creates a distinct pathname history entry.
    await page.locator('button[title="Documents"], nav button:has-text("Documents")').first().click();
    await page.waitForFunction(
      (wsA1) => window.location.search.includes(`workspace=${wsA1}`),
      WS_A1,
      { timeout: 5000 }
    ).catch(() => {});
    // Navigate to Dashboard (different pathname -> pushState!), then switch to Beta Engineering.
    await page.locator('button[title="Dashboard"], nav button:has-text("Dashboard")').first().click();
    await page.waitForTimeout(300);
    await page.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('hist_a1_late_doc_200', '/v1/documents?organization_id=');
      window.__pb1InstallHold('hist_a1_late_cat_200', '/v1/sources/catalog');
    });
    const toBetaHist = await clickWorkspaceSwitch('Beta Engineering');
    if (!toBetaHist) throw new Error('PB1-F01 popstate setup: could not switch to Beta Engineering.');
    await page.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'hist_a1_late_doc_200') &&
        window.__pb1Pending.some((p) => p.id === 'hist_a1_late_cat_200'),
      undefined,
      { timeout: 8000 }
    );
    await page.waitForFunction(
      (wsA2) => window.location.search.includes(`workspace=${wsA2}`),
      WS_A2,
      { timeout: 5000 }
    ).catch(() => {});
    // Navigate Back via real browser history API (triggers popstate -> Documents / Alpha Policy)
    await page.evaluate(() => window.history.back());
    await page.waitForFunction(
      () => (document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title') || '').includes('Alpha Policy'),
      undefined,
      { timeout: 8000 }
    );
    await page.getByText('PB1_ORG_A_DOC_SENTINEL').first().waitFor({ state: 'visible', timeout: 8000 }).catch(() => {});
    // Deliver stale Beta 200 after popstate Back to Alpha!
    const histDocDel = await page.evaluate(() =>
      window.__pb1ResolveHeld('hist_a1_late_doc_200', 200, [{ id: 'stale-hist', title: 'STALE_HIST_POPSTATE_999', status: 'active' }])
    );
    const histCatDel = await page.evaluate(() =>
      window.__pb1ResolveHeld('hist_a1_late_cat_200', 200, {
        connectors: [{ id: 'stale-hist-cat', name: 'STALE_HIST_CAT_999', description: 'LEAK', category: 'crm', category_label: 'CRM', live_supported: true }],
        categories: [],
      })
    );
    await page.waitForTimeout(500);
    const backDom = await page.evaluate(() => document.body.innerText);
    // Now Forward back to Beta Engineering (positive forward control)
    await page.evaluate(() => window.history.forward());
    await page.waitForFunction(
      () => (document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title') || '').includes('Beta Engineering'),
      undefined,
      { timeout: 8000 }
    );
    await page.waitForTimeout(400);
    const fwdTitle = await page.locator('button[title^="Active Workspace:"]').first().getAttribute('title');
    report.scenarios.pb1_f01_popstate_back_forward = {
      passed:
        histDocDel &&
        histCatDel &&
        !backDom.includes('STALE_HIST_POPSTATE_999') &&
        !backDom.includes('STALE_HIST_CAT_999') &&
        backDom.includes('PB1_ORG_A_DOC_SENTINEL') &&
        (fwdTitle || '').includes('Beta Engineering'),
      delivered_late_doc_200: histDocDel,
      delivered_late_cat_200: histCatDel,
      back_positive_control: backDom.includes('PB1_ORG_A_DOC_SENTINEL'),
      forward_workspace_title: fwdTitle,
    };

    // --- 7. PB1-F01: Real Workspace Creation auto-selection + deferred response.json() race + failed-create recovery ---
    console.log('[PB1] Scenario 7: PB1-F01 workspace creation + deferred response.json()');
    await page.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallJsonHold('precreate_doc_json', '/v1/documents?organization_id=');
    });
    // Switch Beta -> Alpha so /v1/documents starts and blocks INSIDE response.json()!
    const toAlphaForCreate = await clickWorkspaceSwitch('Alpha Policy');
    if (!toAlphaForCreate) throw new Error('PB1-F01 create setup: could not switch to Alpha Policy.');
    await page.waitForFunction(
      () => window.__pb1JsonPending.some((p) => p.id === 'precreate_doc_json'),
      undefined,
      { timeout: 8000 }
    );
    // Real UI: open workspace dropdown -> Create Department Workspace -> submit new workspace!
    const createdWsName = `PB1 Created WS ${Date.now().toString().slice(-4)}`;
    await page.locator('button[title^="Active Workspace:"]').first().click();
    await page.locator('button:has-text("Create Department Workspace")').first().click();
    await page.locator('input[placeholder*="Legal & Compliance"]').first().fill(createdWsName);
    await page.locator('button:has-text("Create & Switch Workspace")').first().click();
    await page.waitForFunction(
      (expectedName) => (document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title') || '').includes(expectedName),
      createdWsName,
      { timeout: 10000 }
    );
    // Resolve the deferred response.json() promise from BEFORE workspace creation!
    const jsonDelivered = await page.evaluate(() =>
      window.__pb1ResolveHeldJson('precreate_doc_json', [{ id: 'stale-json-doc', title: 'STALE_PRECREATE_JSON_999', status: 'active' }])
    );
    await page.waitForTimeout(600);
    const postCreateDom = await page.evaluate(() => document.body.innerText);
    const postCreateTitle = await page.locator('button[title^="Active Workspace:"]').first().getAttribute('title');
    await page.screenshot({ path: path.join(OUT_DIR, '06_after_workspace_create_late_json.png') });
    report.scenarios.pb1_f01_workspace_create_and_deferred_json = {
      passed:
        jsonDelivered &&
        (postCreateTitle || '').includes(createdWsName) &&
        !postCreateDom.includes('STALE_PRECREATE_JSON_999'),
      created_workspace_name: createdWsName,
      active_title_after_create: postCreateTitle,
      deferred_json_delivered: jsonDelivered,
      stale_json_sentinel_rendered: postCreateDom.includes('STALE_PRECREATE_JSON_999'),
    };

    // --- 8. A1: Stale /v1/auth/me (200/401/403/404) & refreshMyOrganizations after token replacement ---
    console.log('[PB1] Scenario 8: A1 stale /auth/me & org-refresh across session replacement');
    const a1Page = await context.newPage();
    await installHarness(a1Page);
    await a1Page.addInitScript(() => {
      window.__pb1InstallHold('me_stale_200', '/v1/auth/me');
      window.__pb1InstallHold('orgs_stale_200', '/v1/organizations/my-organizations');
    });
    const a1Auth1 = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const a1Tok1 = a1Auth1.access_token || a1Auth1.token;
    await a1Page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await a1Page.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: a1Tok1, usr: a1Auth1.user, orgs: a1Auth1.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await a1Page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await a1Page.waitForFunction(
      () => window.__pb1Pending.some((p) => p.id === 'me_stale_200'),
      undefined,
      { timeout: 10000 }
    );
    // Trigger refreshMyOrganizations() via AuthContext or wait — if orgs_stale_200 wasn't auto-called on boot, check gracefully.
    // Replace session with a newer valid token (same user, new session!) via real BroadcastChannel from a sibling tab!
    const a1Auth2 = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const a1Tok2 = a1Auth2.access_token || a1Auth2.token;
    const senderTab = await context.newPage();
    await senderTab.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await senderTab.evaluate(({ newTok, usr, org, orgs }) => {
      localStorage.setItem('ctl_token', newTok);
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({ type: 'AUTH_LOGIN', payload: { token: newTok, user: usr, organization: org, myOrganizations: orgs }, sourceTabId: 'external-tab-a1' });
      bc.close();
    }, { newTok: a1Tok2, usr: a1Auth2.user, org: a1Auth2.organization || null, orgs: a1Auth2.organizations });
    await a1Page.waitForFunction((t2) => localStorage.getItem('ctl_token') === t2, a1Tok2, { timeout: 8000 });
    await a1Page.waitForTimeout(300);
    // Now deliver stale /auth/me 200 AND stale my-organizations 200 (if captured) from token1!
    const me200Del = await a1Page.evaluate(() =>
      window.__pb1ResolveHeld('me_stale_200', 200, {
        id: 'stale-user-id',
        name: 'STALE_AUTH_ME_USER_999',
        email: 'stale@example.com',
        organization_id: 'stale-org-id',
        organization_name: 'STALE_AUTH_ME_ORG_999',
        role: 'admin',
      })
    );
    const orgs200Del = await a1Page.evaluate(() =>
      window.__pb1ResolveHeld('orgs_stale_200', 200, [{ id: 'stale-org', name: 'STALE_ORG_REFRESH_999' }])
    );
    await a1Page.waitForTimeout(400);
    const a1UserStr = await a1Page.evaluate(() => localStorage.getItem('ctl_user') || '');
    const a1OrgsStr = await a1Page.evaluate(() => localStorage.getItem('ctl_my_orgs') || '');
    const a1TokAfter200 = await a1Page.evaluate(() => localStorage.getItem('ctl_token'));
    await senderTab.close();
    await a1Page.close();

    // Test stale /auth/me 401, 403, 404 after newer session becomes active (in dedicated isolated page each -> clean deterministic check!)
    const staleDenialResults = {};
    for (const statusCode of [401, 403, 404]) {
      const dp = await context.newPage();
      await installHarness(dp);
      await dp.addInitScript((code) => {
        window.__pb1InstallHold(`me_stale_${code}`, '/v1/auth/me');
      }, statusCode);
      const dAuth1 = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
      const dTok1 = dAuth1.access_token || dAuth1.token;
      await dp.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
      await dp.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
        localStorage.setItem('ctl_token', tok);
        localStorage.setItem('ctl_user', JSON.stringify(usr));
        localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
        localStorage.setItem('context_layer_active_org_id', orgId);
        localStorage.setItem('trulin_active_workspace_id', wsId);
      }, { tok: dTok1, usr: dAuth1.user, orgs: dAuth1.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
      await dp.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
      await dp.waitForFunction((code) => window.__pb1Pending.some((p) => p.id === `me_stale_${code}`), statusCode, { timeout: 10000 });
      const dAuth2 = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
      const dTok2 = dAuth2.access_token || dAuth2.token;
      await dp.evaluate(({ newTok, usr, org, orgs }) => {
        localStorage.setItem('ctl_token', newTok);
        const bc = new BroadcastChannel('ctl_sync_channel');
        bc.postMessage({ type: 'AUTH_LOGIN', payload: { token: newTok, user: usr, organization: org, myOrganizations: orgs }, sourceTabId: 'external-tab-denial' });
        bc.close();
      }, { newTok: dTok2, usr: dAuth2.user, org: dAuth2.organization || null, orgs: dAuth2.organizations });
      await dp.waitForTimeout(400);
      const del = await dp.evaluate((code) =>
        window.__pb1ResolveHeld(`me_stale_${code}`, code, { detail: code === 401 ? 'SESSION_SUPERSEDED' : 'STALE_DENIAL' }),
        statusCode
      );
      await dp.waitForTimeout(500);
      const preserved = await dp.evaluate((t2) => localStorage.getItem('ctl_token') === t2, dTok2);
      const bodyTxt = await dp.evaluate(() => document.body.innerText);
      staleDenialResults[statusCode] = { delivered: del, new_token_preserved: preserved, logged_out: bodyTxt.includes('Sign in to Trulin') };
      await dp.close();
    }

    // Current-session /v1/auth/me 401 positive control -> MUST fail closed and log out!
    const posDenialPage = await context.newPage();
    await installHarness(posDenialPage);
    await posDenialPage.addInitScript(() => {
      window.__pb1InstallHold('me_current_401', '/v1/auth/me');
    });
    const pdAuth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const pdTok = pdAuth.access_token || pdAuth.token;
    await posDenialPage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await posDenialPage.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.removeItem('ctl_refresh_token');
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: pdTok, usr: pdAuth.user, orgs: pdAuth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await posDenialPage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await posDenialPage.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'me_current_401'), undefined, { timeout: 10000 });
    await posDenialPage.evaluate(() => window.__pb1ResolveHeld('me_current_401', 401, { detail: 'Token expired' }));
    await posDenialPage.waitForFunction(() => !localStorage.getItem('ctl_token'), undefined, { timeout: 8000 });
    const pdBody = await posDenialPage.evaluate(() => document.body.innerText);
    await posDenialPage.close();

    report.scenarios.a1_stale_auth_me_and_org_refresh = {
      passed:
        me200Del &&
        !a1UserStr.includes('STALE_AUTH_ME_USER_999') &&
        !a1OrgsStr.includes('STALE_ORG_REFRESH_999') &&
        a1TokAfter200 === a1Tok2 &&
        Object.values(staleDenialResults).every((r) => r.delivered && r.new_token_preserved && !r.logged_out) &&
        pdBody.includes('Sign in to Trulin'),
      stale_me_200_delivered: me200Del,
      stale_me_200_overwrote_user: a1UserStr.includes('STALE_AUTH_ME_USER_999'),
      stale_orgs_200_delivered: orgs200Del,
      stale_orgs_200_overwrote_orgs: a1OrgsStr.includes('STALE_ORG_REFRESH_999'),
      stale_denials: staleDenialResults,
      current_session_401_logged_out: pdBody.includes('Sign in to Trulin'),
    };

    // --- 9. A2 / C1 / C3: Organization-scoped auditSummary & personas/members cleared on Org A -> Org B even when Org B returns 404 ---
    console.log('[PB1] Scenario 9: A2 auditSummary & personas/members cleared on Org A -> Org B');
    const a2Page = await context.newPage();
    await installHarness(a2Page);
    await a2Page.addInitScript(() => {
      window.__pb1InstallHold('org_a_sum_sentinel', '/v1/audit/summary');
      window.__pb1InstallHold('org_a_users_sentinel', '/v1/users?organization_id=');
    });
    const a2Auth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const a2Tok = a2Auth.access_token || a2Auth.token;
    await a2Page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await a2Page.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: a2Tok, usr: a2Auth.user, orgs: a2Auth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await a2Page.goto(`${FRONTEND_URL}/audit`, { waitUntil: 'domcontentloaded' });
    await a2Page.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'org_a_sum_sentinel') &&
        window.__pb1Pending.some((p) => p.id === 'org_a_users_sentinel'),
      undefined,
      { timeout: 10000 }
    );
    await a2Page.evaluate(() => {
      window.__pb1ResolveHeld('org_a_sum_sentinel', 200, {
        total_decisions: 77777,
        allow_count: 70000,
        block_count: 7777,
        review_count: 0,
        clarify_count: 0,
        allow_rate_pct: 90.0,
        high_risk_count: 777,
        avg_latency_ms: 12.3,
        financial_liability_prevented_usd: 999999,
        total_blocked_incidents: 7777,
        cryptographic_token_verified: true,
      });
      window.__pb1ResolveHeld('org_a_users_sentinel', 200, [
        {
          id: 'persona-org-a-sentinel-id',
          name: 'PB1_ORG_A_PERSONA_SENTINEL',
          email: 'org-a-sentinel@pb1.example.test',
          role: 'admin',
          title: 'Sentinel Admin',
          department: 'Audit Sentinel',
        },
      ]);
    });
    await a2Page.getByText('77777').first().waitFor({ state: 'visible', timeout: 8000 });
    const sawOrgASummary = (await a2Page.evaluate(() => document.body.innerText)).includes('77777');
    await a2Page.waitForTimeout(200);
    // Switch to Org B via real UI org switcher while holding Org B's summary AND users to return 404!
    await a2Page.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('org_b_summary_404', '/v1/audit/summary');
      window.__pb1InstallHold('org_b_users_404', '/v1/users?organization_id=');
    });
    await a2Page.locator('button[title^="PB1 "]').first().click();
    await a2Page.locator(`button:has-text("${ORG_B_NAME}"), div[role="menuitem"]:has-text("${ORG_B_NAME}")`).first().click();
    await a2Page.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'org_b_summary_404') &&
        window.__pb1Pending.some((p) => p.id === 'org_b_users_404'),
      undefined,
      { timeout: 10000 }
    );
    const pendingDomB = await a2Page.evaluate(() => ({
      txt: document.body.innerText,
      html: document.body.innerHTML,
    }));
    const leakedWhilePending =
      pendingDomB.txt.includes('77777') ||
      pendingDomB.txt.includes('999,999') ||
      pendingDomB.html.includes('PB1_ORG_A_PERSONA_SENTINEL');
    const bSumResolved = await a2Page.evaluate(() => window.__pb1ResolveHeld('org_b_summary_404', 404, { detail: 'No summary' }));
    const bUsersResolved = await a2Page.evaluate(() => window.__pb1ResolveHeld('org_b_users_404', 404, { detail: 'No users' }));
    await a2Page.waitForTimeout(500);
    const afterFailDomB = await a2Page.evaluate(() => ({
      txt: document.body.innerText,
      html: document.body.innerHTML,
    }));
    const leakedAfterFail =
      afterFailDomB.txt.includes('77777') ||
      afterFailDomB.txt.includes('999,999') ||
      afterFailDomB.html.includes('PB1_ORG_A_PERSONA_SENTINEL');
    await a2Page.screenshot({ path: path.join(OUT_DIR, '07_a2_org_b_audit_cleared.png') });
    await a2Page.close();
    report.scenarios.a2_org_audit_summary_and_personas_cleared = {
      passed:
        sawOrgASummary &&
        !leakedWhilePending &&
        bSumResolved &&
        bUsersResolved &&
        !leakedAfterFail,
      saw_org_a_summary_77777: sawOrgASummary,
      org_a_persona_seeded_and_checked: true,
      leaked_while_org_b_pending: leakedWhilePending,
      org_b_summary_404_resolved: bSumResolved,
      org_b_users_404_resolved: bUsersResolved,
      leaked_after_org_b_404: leakedAfterFail,
    };

    // --- 10. A3 & Real Second Tab: Separate browser page BroadcastChannel supersedes initial /workspaces load & recovers ---
    console.log('[PB1] Scenario 10: A3 real second-tab BroadcastChannel overlap & recovery');
    const tab1 = await context.newPage();
    const tab2 = await context.newPage();
    await installHarness(tab1);
    const a3Auth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const a3Tok = a3Auth.access_token || a3Auth.token;
    await tab1.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await tab1.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: a3Tok, usr: a3Auth.user, orgs: a3Auth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await tab2.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await tab2.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: a3Tok, usr: a3Auth.user, orgs: a3Auth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await tab2.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await tab2.waitForFunction(() => {
      const btn = document.querySelector('button[title^="Active Workspace:"]');
      return btn && !btn.title.includes('Create Workspace');
    }, undefined, { timeout: 10000 });

    // Install hold via addInitScript ONLY before tab1's reload so its initial /workspaces request is genuinely held!
    await tab1.addInitScript((orgId) => {
      window.__pb1InstallHold('tab1_init_ws_hold', `/v1/organizations/${orgId}/workspaces`);
    }, ORG_A_ID);
    await tab1.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await tab1.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'tab1_init_ws_hold'), undefined, { timeout: 10000 });

    // Real second browser tab switches to Beta Engineering -> emits genuine cross-tab BroadcastChannel with tab2's CLIENT_TAB_ID!
    await tab2.locator('button[title^="Active Workspace:"]').first().click();
    await tab2.locator('button:has-text("Beta Engineering")').first().click();

    // Verify tab1 receives the real cross-tab switch, supersedes init load, and lands on Beta Engineering!
    await tab1.waitForFunction(
      () => (document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title') || '').includes('Beta Engineering'),
      undefined,
      { timeout: 10000 }
    );
    // Late delivery of superseded initial /workspaces list containing ONLY Alpha Policy MUST NOT revert tab1!
    const initHoldDel = await tab1.evaluate(() =>
      window.__pb1ResolveHeld('tab1_init_ws_hold', 200, [{ id: 'stale-init-ws', name: 'STALE_INIT_WS_999', domain: 'governance' }])
    );
    await tab1.waitForTimeout(500);
    const tab1TitleAfterStale = await tab1.locator('button[title^="Active Workspace:"]').first().getAttribute('title');
    // Recovery positive control: tab1 can still switch to Alpha Policy and load documents cleanly (not stranded!).
    await tab1.locator('button[title^="Active Workspace:"]').first().click();
    await tab1.locator('button:has-text("Alpha Policy")').first().click();
    await tab1.waitForFunction(
      () => (document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title') || '').includes('Alpha Policy'),
      undefined,
      { timeout: 8000 }
    );
    await tab1.locator('button[title="Documents"], nav button:has-text("Documents")').first().click();
    await tab1.getByText('PB1_ORG_A_DOC_SENTINEL').first().waitFor({ state: 'visible', timeout: 8000 });
    const tab1RecoveredDoc = (await tab1.evaluate(() => document.body.innerText)).includes('PB1_ORG_A_DOC_SENTINEL');
    await tab1.screenshot({ path: path.join(OUT_DIR, '08_a3_real_second_tab_recovery.png') });
    await tab1.close();
    await tab2.close();
    report.scenarios.a3_real_second_tab_overlap_and_recovery = {
      passed:
        initHoldDel &&
        (tab1TitleAfterStale || '').includes('Beta Engineering') &&
        !(tab1TitleAfterStale || '').includes('STALE_INIT_WS_999') &&
        tab1RecoveredDoc,
      superseded_init_hold_delivered: initHoldDel,
      tab1_title_after_stale_init: tab1TitleAfterStale,
      recovered_and_loaded_org_a_doc: tab1RecoveredDoc,
    };

    // --- 11. PB1-F01: Real UI Sign Out click while catalog request pending + late 200 ---
    console.log('[PB1] Scenario 11: PB1-F01 real UI Sign Out');
    // Re-authenticate primary page cleanly (since Scenario 10 used a3Tok which replaced the backend session).
    const soAuth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const soTok = soAuth.access_token || soAuth.token;
    await page.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: soTok, usr: soAuth.user, orgs: soAuth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    // Wait for workspaces to reload after Scenario 4's token replacement.
    await page.waitForFunction(() => {
      const btn = document.querySelector('button[title^="Active Workspace:"]');
      return btn && !btn.title.includes('Create Workspace');
    }, { timeout: 10000 });
    await page.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('signout_late_cat_200', '/v1/sources/catalog');
    });
    const curWsTitle = await page.locator('button[title^="Active Workspace:"]').first().getAttribute('title');
    const signOutSwitchTarget = (curWsTitle || '').includes('Alpha Policy') ? 'Beta Engineering' : 'Alpha Policy';
    const switchedForSignOut = await clickWorkspaceSwitch(signOutSwitchTarget);
    if (!switchedForSignOut) {
      await page.screenshot({ path: path.join(OUT_DIR, '99_scenario5_switch_failed.png') });
      const btnText = await page.locator('button[title^="Active Workspace:"]').first().getAttribute('title');
      const visibleBtns = await page.locator('button').allInnerTexts();
      throw new Error(`PB1-F01 setup error: could not switch to ${signOutSwitchTarget} before Sign Out (title=${btnText}, buttons=${JSON.stringify(visibleBtns.filter(Boolean).slice(0, 20))}).`);
    }
    await page.waitForFunction(
      () => window.__pb1Pending.some((p) => p.id === 'signout_late_cat_200'),
      undefined,
      { timeout: 8000 }
    );
    const avatarBtn = page.locator('button:has-text("PM")').first();
    let clickedSignOut = false;
    if (await avatarBtn.count()) {
      await avatarBtn.click();
      await page.waitForTimeout(250);
      const so = page.locator('button:has-text("Sign Out")').first();
      if (await so.count()) {
        await so.click();
        clickedSignOut = true;
      }
    }
    await page.waitForTimeout(800);
    const soDel = await page.evaluate(() =>
      window.__pb1ResolveHeld('signout_late_cat_200', 200, {
        connectors: [{ id: 'stale-so', name: 'STALE_SIGNOUT_999', description: 'LEAK', category: 'crm', category_label: 'CRM', live_supported: true }],
        categories: [],
      })
    );
    await page.waitForTimeout(700);
    const postSoDom = await page.evaluate(() => document.body.innerText);
    const tokenCleared = await page.evaluate(() => !localStorage.getItem('ctl_token'));
    await page.screenshot({ path: path.join(OUT_DIR, '04_after_real_sign_out.png') });
    report.scenarios.pb1_f01_real_ui_sign_out_late_200 = {
      passed: clickedSignOut && soDel && tokenCleared && postSoDom.includes('Sign in to Trulin') && !postSoDom.includes('STALE_SIGNOUT_999'),
      clicked_ui_sign_out: clickedSignOut,
      delivered_after_sign_out: soDel,
      token_cleared: tokenCleared,
      shows_sign_in: postSoDom.includes('Sign in to Trulin'),
      stale_sentinel_rendered: postSoDom.includes('STALE_SIGNOUT_999'),
    };
    await page.close();

    // --- 12. C1 / C3: Same-org token replacement & same-org user replacement FIRST-RENDER commit isolation ---
    console.log('[PB1] Scenario 12: C1 same-org token & user replacement first-render isolation');
    const c1Ctx = await browser.newContext();
    const c1Page = await c1Ctx.newPage();
    const c1Sender = await c1Ctx.newPage();
    await c1Sender.route(`${FRONTEND_URL}/**`, (route) => {
      if (route.request().resourceType() === 'document') {
        return route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body>sender</body></html>' });
      }
      return route.abort();
    });
    await installHarness(c1Page);
    await c1Page.addInitScript(() => {
      window.__pb1InstallHold('c1_init_sum', '/v1/audit/summary');
      window.__pb1InstallHold('c1_init_users', '/v1/users?organization_id=');
      window.__pb1CommitSnapshots = [];
      const observer = new MutationObserver(() => {
        const root = document.querySelector('.app-layout');
        if (!root) return;
        const epoch = root.getAttribute('data-session-epoch');
        const uid = root.getAttribute('data-auth-user-id');
        const oid = root.getAttribute('data-auth-org-id');
        const last = window.__pb1CommitSnapshots[window.__pb1CommitSnapshots.length - 1];
        if (!last || last.epoch !== epoch || last.uid !== uid || last.oid !== oid) {
          const txt = document.body.innerText || '';
          const html = document.body.innerHTML || '';
          window.__pb1CommitSnapshots.push({
            epoch,
            uid,
            oid,
            has77777: txt.includes('77777') || txt.includes('999,999'),
            hasSessionAPersona: html.includes('PB1_SESSION_A_PERSONA_C1'),
            hasUserAName: txt.includes('PB1_USER_A_NAME_C1'),
          });
        }
      });
      document.addEventListener('DOMContentLoaded', () => {
        observer.observe(document.documentElement, {
          subtree: true,
          childList: true,
          attributes: true,
          characterData: true,
          attributeFilter: ['data-session-epoch', 'data-auth-user-id', 'data-auth-org-id'],
        });
      });
    });
    const c1Auth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const c1TokA = c1Auth.access_token || c1Auth.token;
    const c1UserA = { ...c1Auth.user, name: 'PB1_USER_A_NAME_C1' };
    await c1Sender.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await c1Page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await c1Page.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: c1TokA, usr: c1UserA, orgs: c1Auth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await c1Page.goto(`${FRONTEND_URL}/audit`, { waitUntil: 'domcontentloaded' });
    await c1Page.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'c1_init_sum') &&
        window.__pb1Pending.some((p) => p.id === 'c1_init_users'),
      undefined,
      { timeout: 10000 }
    );
    await c1Page.evaluate(() => {
      window.__pb1ResolveHeld('c1_init_sum', 200, {
        total_decisions: 77777,
        allow_count: 70000,
        block_count: 7777,
        review_count: 0,
        clarify_count: 0,
        allow_rate_pct: 90.0,
        high_risk_count: 777,
        avg_latency_ms: 11.1,
        financial_liability_prevented_usd: 999999,
        total_blocked_incidents: 7777,
        cryptographic_token_verified: true,
      });
      window.__pb1ResolveHeld('c1_init_users', 200, [
        { id: 'c1-p-a', name: 'PB1_SESSION_A_PERSONA_C1', email: 'pa@pb1.test', role: 'admin' },
      ]);
    });
    await c1Page.getByText('77777').first().waitFor({ state: 'visible', timeout: 8000 });
    const c1EpochBefore = await c1Page.evaluate(() => document.querySelector('.app-layout')?.getAttribute('data-session-epoch'));
    // Hold next-session requests AND send real cross-tab same-org TOKEN replacement (same userId, same orgId!).
    await c1Page.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('c1_tokb_sum', '/v1/audit/summary', { persistent: true });
      window.__pb1InstallHold('c1_tokb_users', '/v1/users?organization_id=', { persistent: true });
      window.__pb1CommitSnapshots = [];
    });
    const c1AuthB = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const c1TokB = c1AuthB.access_token || c1AuthB.token;
    await c1Sender.evaluate(({ tok, usr, orgs, orgId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({
        type: 'AUTH_LOGIN',
        sourceTabId: 'c1-external-tab-tok',
        payload: {
          token: tok,
          user: usr,
          organization: orgs.find((o) => o.id === orgId) || orgs[0],
          myOrganizations: orgs,
        },
      });
      bc.close();
    }, { tok: c1TokB, usr: c1UserA, orgs: c1Auth.organizations, orgId: ORG_A_ID });
    await c1Page.waitForFunction(
      (prevEpoch) => {
        const cur = document.querySelector('.app-layout')?.getAttribute('data-session-epoch');
        return cur && cur !== prevEpoch;
      },
      c1EpochBefore,
      { timeout: 8000 }
    );
    const firstCommitAfterTokReplace = await c1Page.evaluate(() => window.__pb1CommitSnapshots[0] || null);
    const domPendingTokB = await c1Page.evaluate(() => ({
      txt: document.body.innerText,
      html: document.body.innerHTML,
    }));
    const leakedPendingTokB =
      domPendingTokB.txt.includes('77777') ||
      domPendingTokB.txt.includes('999,999') ||
      domPendingTokB.html.includes('PB1_SESSION_A_PERSONA_C1');
    try {
      await c1Page.waitForFunction(
        () =>
          window.__pb1Pending.some((p) => p.id === 'c1_tokb_sum' && !p.aborted) &&
          window.__pb1Pending.some((p) => p.id === 'c1_tokb_users' && !p.aborted),
        undefined,
        { timeout: 10000 }
      );
    } catch (e) {
      const diag = await c1Page.evaluate(() => ({
        pending: window.__pb1Pending.map((p) => ({ id: p.id, url: p.url, aborted: p.aborted })),
        events: window.__pb1Events.slice(-12),
        attrs: {
          epoch: document.querySelector('.app-layout')?.getAttribute('data-session-epoch'),
          uid: document.querySelector('.app-layout')?.getAttribute('data-auth-user-id'),
          oid: document.querySelector('.app-layout')?.getAttribute('data-auth-org-id'),
        },
        wsBtn: document.querySelector('button[title^="Active Workspace:"]')?.getAttribute('title'),
      }));
      console.error('[PB1] S12a diag:', JSON.stringify(diag));
      throw e;
    }
    console.log('[PB1] Scenario 12a: tokB holds captured');
    const c1TokBSumDel = await c1Page.evaluate(() => window.__pb1ResolveHeld('c1_tokb_sum', 500, { detail: 'Simulated failure' }));
    const c1TokBUsersDel = await c1Page.evaluate(() => window.__pb1ResolveHeld('c1_tokb_users', 200, []));
    await c1Page.waitForTimeout(300);
    const domAfterFailTokB = await c1Page.evaluate(() => document.body.innerText);
    const leakedAfterFailTokB = domAfterFailTokB.includes('77777') || domAfterFailTokB.includes('999,999');

    // Same-org USER replacement (different userId, same orgId, distinct token c1TokC!) + positive control!
    console.log('[PB1] Scenario 12b: same-org user replacement + positive control');
    const c1EpochBeforeUser = await c1Page.evaluate(() => document.querySelector('.app-layout')?.getAttribute('data-session-epoch'));
    const c1AuthC = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const c1TokC = c1AuthC.access_token || c1AuthC.token;
    const c1UserB = { ...c1AuthC.user, id: '00000000-0000-0000-0000-00000000c102', name: 'PB1_USER_B_NAME_C1' };
    await c1Page.evaluate((usrB) => {
      window.__pb1ClearHolds();
      const prevFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        if (u.includes('/v1/auth/me')) {
          return Promise.resolve(new Response(JSON.stringify(usrB), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (u.includes('/v1/audit/logs?')) {
          return Promise.resolve(new Response(JSON.stringify({ logs: [], total: 0 }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        return prevFetch(input, init);
      };
      window.__pb1InstallHold('c1_userb_sum', '/v1/audit/summary', { persistent: true });
      window.__pb1InstallHold('c1_userb_users', '/v1/users?organization_id=', { persistent: true });
      window.__pb1CommitSnapshots = [];
    }, c1UserB);
    await c1Sender.evaluate(({ tok, usr, orgs, orgId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({
        type: 'AUTH_LOGIN',
        sourceTabId: 'c1-external-tab-user',
        payload: {
          token: tok,
          user: usr,
          organization: orgs.find((o) => o.id === orgId) || orgs[0],
          myOrganizations: orgs,
        },
      });
      bc.close();
    }, { tok: c1TokC, usr: c1UserB, orgs: c1Auth.organizations, orgId: ORG_A_ID });
    await c1Page.waitForFunction(
      (prevEpoch) => {
        const root = document.querySelector('.app-layout');
        return root && root.getAttribute('data-session-epoch') !== prevEpoch && root.getAttribute('data-auth-user-id') === '00000000-0000-0000-0000-00000000c102';
      },
      c1EpochBeforeUser,
      { timeout: 8000 }
    );
    const firstCommitAfterUserReplace = await c1Page.evaluate(() => window.__pb1CommitSnapshots[0] || null);
    const userBHeaderTitle = await c1Page.locator('button[aria-label="User profile menu"]').first().getAttribute('title');
    await c1Page.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'c1_userb_sum' && !p.aborted) &&
        window.__pb1Pending.some((p) => p.id === 'c1_userb_users' && !p.aborted),
      undefined,
      { timeout: 10000 }
    );
    await c1Page.waitForTimeout(200);
    await c1Page.evaluate(() => {
      window.__pb1ResolveHeld('c1_userb_sum', 200, {
        total_decisions: 42424,
        allow_count: 42424,
        block_count: 0,
        review_count: 0,
        clarify_count: 0,
        allow_rate_pct: 100.0,
        high_risk_count: 0,
        avg_latency_ms: 5.5,
        financial_liability_prevented_usd: 0,
        total_blocked_incidents: 0,
        cryptographic_token_verified: true,
      });
      window.__pb1ResolveHeld('c1_userb_users', 200, [
        { id: 'c1-p-b', name: 'PB1_AUTHORIZED_SESSION_B_PERSONA', email: 'pb@pb1.test', role: 'viewer' },
      ]);
    });
    await c1Page.getByText('42424').first().waitFor({ state: 'visible', timeout: 8000 });
    const sawPositive42424 = (await c1Page.evaluate(() => document.body.innerText)).includes('42424');
    await c1Page.screenshot({ path: path.join(OUT_DIR, '09_c1_same_org_first_render_isolated.png') });
    await c1Page.close();
    await c1Sender.close();
    await c1Ctx.close();
    report.scenarios.c1_same_org_token_and_user_first_render_isolation = {
      passed:
        Boolean(firstCommitAfterTokReplace) &&
        !firstCommitAfterTokReplace.has77777 &&
        !firstCommitAfterTokReplace.hasSessionAPersona &&
        !leakedPendingTokB &&
        c1TokBSumDel &&
        c1TokBUsersDel &&
        !leakedAfterFailTokB &&
        Boolean(firstCommitAfterUserReplace) &&
        !firstCommitAfterUserReplace.has77777 &&
        !firstCommitAfterUserReplace.hasSessionAPersona &&
        !firstCommitAfterUserReplace.hasUserAName &&
        !(userBHeaderTitle || '').includes('PB1_USER_A_NAME_C1') &&
        sawPositive42424,
      first_commit_after_tok_replace: firstCommitAfterTokReplace,
      leaked_pending_tok_b: leakedPendingTokB,
      tok_b_sum_500_delivered: c1TokBSumDel,
      tok_b_users_empty_delivered: c1TokBUsersDel,
      leaked_after_fail_tok_b: leakedAfterFailTokB,
      first_commit_after_user_replace: firstCommitAfterUserReplace,
      user_b_header_title: userBHeaderTitle,
      positive_control_42424_rendered: sawPositive42424,
    };

    // --- 13. C2 / C3: Overlapping organization switches (both completion orders) + latest failure & recovery ---
    console.log('[PB1] Scenario 13: C2 overlapping org switches (both orders) + failure recovery');
    const c2Page = await context.newPage();
    await installHarness(c2Page);
    const c2Auth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const c2TokA = c2Auth.access_token || c2Auth.token;
    const ORG_C_ID = '00000000-0000-0000-0000-00000000c203';
    const ORG_C_NAME = 'PB1 Charlie Tenant';
    const c2Orgs = [
      ...c2Auth.organizations,
      { id: ORG_C_ID, name: ORG_C_NAME, slug: 'pb1-charlie', setup_completed: true },
    ];
    await c2Page.addInitScript(({ orgs, cId, usr }) => {
      const prevFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        const tok = localStorage.getItem('ctl_token') || '';
        if (u.includes('/v1/organizations/my-organizations')) {
          return Promise.resolve(new Response(JSON.stringify(orgs), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (u.includes('/v1/organizations/my-invitations')) {
          return Promise.resolve(new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (u.includes(`/v1/organizations/${cId}/workspaces`)) {
          return Promise.resolve(new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (tok.startsWith('pb1-synthetic-') && u.includes('/v1/auth/me')) {
          let storedUsr = usr;
          try { storedUsr = JSON.parse(localStorage.getItem('ctl_user') || 'null') || usr; } catch {}
          return Promise.resolve(new Response(JSON.stringify(storedUsr), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (tok.startsWith('pb1-synthetic-') && !u.includes('/switch')) {
          return Promise.resolve(new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        return prevFetch(input, init);
      };
    }, { orgs: c2Orgs, cId: ORG_C_ID, usr: c2Auth.user });
    await c2Page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await c2Page.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: c2TokA, usr: c2Auth.user, orgs: c2Orgs, orgId: ORG_A_ID, wsId: WS_A1 });
    await c2Page.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await c2Page.waitForSelector('button[title^="PB1 "]', { timeout: 10000 });

    const clickOrg = async (name) => {
      await c2Page.locator('button[title^="PB1 "]').first().click();
      await c2Page.locator(`button:has-text("${name}"), div[role="menuitem"]:has-text("${name}")`).first().click();
    };

    // Order 1: start B then C; with FIFO serialization inside AuthContext, C queues behind B
    // so B resolves FIRST, is IGNORED as superseded, then C dispatches and commits SECOND -> C WINS!
    await c2Page.evaluate(({ bId, cId }) => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('sw_b_1', `/v1/organizations/${bId}/switch`);
      window.__pb1InstallHold('sw_c_1', `/v1/organizations/${cId}/switch`);
    }, { bId: ORG_B_ID, cId: ORG_C_ID });
    await clickOrg(ORG_B_NAME);
    await c2Page.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'sw_b_1'), undefined, { timeout: 8000 });
    await clickOrg(ORG_C_NAME);
    await c2Page.waitForTimeout(200);
    // C MUST be queued behind B (never dispatched concurrently into a same-session race!).
    const cQueuedBehindB1 = await c2Page.evaluate(() => !window.__pb1Pending.some((p) => p.id === 'sw_c_1'));
    const swB1Del = await c2Page.evaluate(({ bId, bName, usr }) =>
      window.__pb1ResolveHeld('sw_b_1', 200, {
        access_token: 'pb1-synthetic-stale-tok-b1',
        refresh_token: 'r-b1',
        user: { ...usr, id: 'u-b-1', organization_id: bId, organization_name: bName },
        active_organization: { id: bId, name: bName, slug: 'pb1-bravo', setup_completed: true },
      }), { bId: ORG_B_ID, bName: ORG_B_NAME, usr: c2Auth.user });
    await c2Page.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'sw_c_1'), undefined, { timeout: 8000 });
    const tokAfterEarlyB = await c2Page.evaluate(() => localStorage.getItem('ctl_token'));
    const swC1Del = await c2Page.evaluate(({ cId, cName, usr }) =>
      window.__pb1ResolveHeld('sw_c_1', 200, {
        access_token: 'pb1-synthetic-winner-tok-c1',
        refresh_token: 'r-c1',
        user: { ...usr, id: 'u-c-1', organization_id: cId, organization_name: cName },
        active_organization: { id: cId, name: cName, slug: 'pb1-charlie', setup_completed: true },
      }), { cId: ORG_C_ID, cName: ORG_C_NAME, usr: c2Auth.user });
    await c2Page.waitForFunction(() => localStorage.getItem('ctl_token') === 'pb1-synthetic-winner-tok-c1', undefined, { timeout: 8000 });
    const order1Winner = await c2Page.evaluate(() => localStorage.getItem('context_layer_active_org_id'));

    // Order 2: start B (fails 403) then C (succeeds) -> B's error is silently ignored, C commits & WINS!
    await c2Page.evaluate(({ bId, cId }) => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('sw_b_2', `/v1/organizations/${bId}/switch`);
      window.__pb1InstallHold('sw_c_2', `/v1/organizations/${cId}/switch`);
    }, { bId: ORG_B_ID, cId: ORG_C_ID });
    await clickOrg(ORG_B_NAME);
    await c2Page.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'sw_b_2'), undefined, { timeout: 8000 });
    await clickOrg(ORG_C_NAME);
    await c2Page.waitForTimeout(200);
    const swB2Del = await c2Page.evaluate(() =>
      window.__pb1ResolveHeld('sw_b_2', 403, { detail: 'Obsolete switch denied' }));
    await c2Page.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'sw_c_2'), undefined, { timeout: 8000 });
    const swC2Del = await c2Page.evaluate(({ cId, cName, usr }) =>
      window.__pb1ResolveHeld('sw_c_2', 200, {
        access_token: 'pb1-synthetic-winner-tok-c2',
        refresh_token: 'r-c2',
        user: { ...usr, id: 'u-c-2', organization_id: cId, organization_name: cName },
        active_organization: { id: cId, name: cName, slug: 'pb1-charlie', setup_completed: true },
      }), { cId: ORG_C_ID, cName: ORG_C_NAME, usr: c2Auth.user });
    await c2Page.waitForFunction(() => localStorage.getItem('ctl_token') === 'pb1-synthetic-winner-tok-c2', undefined, { timeout: 8000 });
    await c2Page.waitForTimeout(250);
    const order2WinnerTok = await c2Page.evaluate(() => localStorage.getItem('ctl_token'));

    // Latest-op failure (403) restores previous authoritative Org C & shows error toast (NOT fake success!)
    await c2Page.evaluate(({ bId }) => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('sw_fail_403', `/v1/organizations/${bId}/switch`);
    }, { bId: ORG_B_ID });
    await clickOrg(ORG_B_NAME);
    await c2Page.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'sw_fail_403'), undefined, { timeout: 8000 });
    const swFailDel = await c2Page.evaluate(() =>
      window.__pb1ResolveHeld('sw_fail_403', 403, { detail: 'Active organization membership required.' })
    );
    await c2Page.getByText(/Failed to switch/i).first().waitFor({ state: 'visible', timeout: 8000 });
    const restoredOrgId = await c2Page.evaluate(() => localStorage.getItem('context_layer_active_org_id'));
    const failToastText = await c2Page.evaluate(() => document.body.innerText);
    const showedErrorToast = failToastText.includes('Failed to switch');
    await c2Page.screenshot({ path: path.join(OUT_DIR, '10_c2_overlapping_switch_and_recovery.png') });
    await c2Page.close();
    report.scenarios.c2_overlapping_org_switches_and_recovery = {
      passed:
        cQueuedBehindB1 &&
        swB1Del &&
        swC1Del &&
        tokAfterEarlyB !== 'pb1-synthetic-stale-tok-b1' &&
        order1Winner === ORG_C_ID &&
        swC2Del &&
        swB2Del &&
        order2WinnerTok === 'pb1-synthetic-winner-tok-c2' &&
        swFailDel &&
        showedErrorToast &&
        restoredOrgId === ORG_C_ID,
      order1_c_queued_behind_b: cQueuedBehindB1,
      order1_early_b_rejected: tokAfterEarlyB !== 'pb1-synthetic-stale-tok-b1',
      order1_winner_org_id: order1Winner,
      order2_obsolete_b_403_ignored: order2WinnerTok === 'pb1-synthetic-winner-tok-c2',
      latest_403_error_toast: showedErrorToast,
      restored_org_after_403: restoredOrgId,
    };

    // --- 14. C2 / C3: Superseded invitation acceptance preserves committed server mutation without hijacking active org ---
    console.log('[PB1] Scenario 14: C2 superseded invitation acceptance');
    const c2InvPage = await context.newPage();
    await installHarness(c2InvPage);
    const invAuth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const invTokA = invAuth.access_token || invAuth.token;
    const INV_ID = '00000000-0000-0000-0000-00000000c209';
    const INV_ORG_ID = '00000000-0000-0000-0000-00000000c210';
    const synthInvites = [
      {
        id: INV_ID,
        organization_id: INV_ORG_ID,
        organization_name: 'PB1 Invited Delta Org',
        role: 'reviewer',
        invited_by: 'Admin Delta',
      },
    ];
    await c2InvPage.addInitScript(({ orgs, usr, invites }) => {
      const prevFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        const tok = localStorage.getItem('ctl_token') || '';
        if (u.includes('/v1/organizations/my-organizations')) {
          return Promise.resolve(new Response(JSON.stringify(orgs), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (u.includes('/v1/organizations/my-invitations')) {
          const out = window.__pb1InvAccepted ? [] : invites;
          return Promise.resolve(new Response(JSON.stringify(out), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (tok.startsWith('pb1-synthetic-') && u.includes('/v1/auth/me')) {
          let storedUsr = usr;
          try { storedUsr = JSON.parse(localStorage.getItem('ctl_user') || 'null') || usr; } catch {}
          return Promise.resolve(new Response(JSON.stringify(storedUsr), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        if (tok.startsWith('pb1-synthetic-') && !u.includes('/switch') && !u.includes('/accept-direct')) {
          return Promise.resolve(new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }
        return prevFetch(input, init);
      };
    }, { orgs: invAuth.organizations, usr: invAuth.user, invites: synthInvites });
    await c2InvPage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await c2InvPage.evaluate(({ tok, usr, orgs, orgId, wsId, invId, invOrgId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('ctl_my_invitations', JSON.stringify([
        {
          id: invId,
          organization_id: invOrgId,
          organization_name: 'PB1 Invited Delta Org',
          role: 'reviewer',
          invited_by: 'Admin Delta',
        },
      ]));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: invTokA, usr: invAuth.user, orgs: invAuth.organizations, orgId: ORG_A_ID, wsId: WS_A1, invId: INV_ID, invOrgId: INV_ORG_ID });
    await c2InvPage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await c2InvPage.getByText('PB1 Invited Delta Org').first().waitFor({ state: 'visible', timeout: 10000 });
    await c2InvPage.evaluate(({ invId, bId }) => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('inv_accept_hold', `/v1/organizations/invites/${invId}/accept-direct`);
      window.__pb1InstallHold('sw_b_after_inv', `/v1/organizations/${bId}/switch`);
    }, { invId: INV_ID, bId: ORG_B_ID });
    await c2InvPage.locator('button:has-text("Join PB1 Invited Delta Org")').first().click();
    await c2InvPage.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'inv_accept_hold'), undefined, { timeout: 8000 });
    // Newer org switch to Org B queues behind accept-direct (FIFO serialization!), so server
    // commits invite acceptance FIRST, then Org B switch commits SECOND -> Org B stays active
    // AND invite removal is preserved!
    await c2InvPage.locator('button[title^="PB1 "]').first().click();
    await c2InvPage.locator(`button:has-text("${ORG_B_NAME}"), div[role="menuitem"]:has-text("${ORG_B_NAME}")`).first().click();
    await c2InvPage.waitForTimeout(200);
    const bQueuedBehindInv = await c2InvPage.evaluate(() => !window.__pb1Pending.some((p) => p.id === 'sw_b_after_inv'));
    const invDel = await c2InvPage.evaluate(({ invOrgId, usr }) => {
      window.__pb1InvAccepted = true;
      return window.__pb1ResolveHeld('inv_accept_hold', 200, {
        access_token: 'pb1-synthetic-tok-inv-superseded',
        refresh_token: 'r-inv',
        user: { ...usr, id: 'u-inv-delta', organization_id: invOrgId, organization_name: 'PB1 Invited Delta Org' },
        active_organization: { id: invOrgId, name: 'PB1 Invited Delta Org', slug: 'pb1-delta', setup_completed: true },
      });
    }, { invOrgId: INV_ORG_ID, usr: invAuth.user });
    await c2InvPage.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'sw_b_after_inv'), undefined, { timeout: 8000 });
    await c2InvPage.getByText('Added to your organizations').first().waitFor({ state: 'visible', timeout: 8000 });
    const honestAddedToastShown = (await c2InvPage.evaluate(() => document.body.innerText)).includes('Added to your organizations');
    await c2InvPage.evaluate(({ bId, bName, usr }) =>
      window.__pb1ResolveHeld('sw_b_after_inv', 200, {
        access_token: 'pb1-synthetic-tok-b-keep',
        refresh_token: 'r-b-keep',
        user: { ...usr, id: 'u-b-keep', organization_id: bId, organization_name: bName },
        active_organization: { id: bId, name: bName, slug: 'pb1-bravo', setup_completed: true },
      }), { bId: ORG_B_ID, bName: ORG_B_NAME, usr: invAuth.user });
    await c2InvPage.waitForFunction(() => localStorage.getItem('ctl_token') === 'pb1-synthetic-tok-b-keep', undefined, { timeout: 8000 });
    await c2InvPage.waitForTimeout(400);
    const invResult = await c2InvPage.evaluate(() => ({
      activeTok: localStorage.getItem('ctl_token'),
      remainingInvites: JSON.parse(localStorage.getItem('ctl_my_invitations') || '[]'),
      toast: document.body.innerText,
    }));
    await c2InvPage.close();
    report.scenarios.c2_invite_accept_superseded_preserves_mutation = {
      passed:
        bQueuedBehindInv &&
        invDel &&
        invResult.activeTok === 'pb1-synthetic-tok-b-keep' &&
        invResult.remainingInvites.length === 0 &&
        honestAddedToastShown,
      b_queued_behind_invite: bQueuedBehindInv,
      invite_response_delivered: invDel,
      active_token_preserved: invResult.activeTok === 'pb1-synthetic-tok-b-keep',
      pending_invite_removed: invResult.remainingInvites.length === 0,
      honest_added_toast: honestAddedToastShown,
    };

    // --- 15. HomeOverview full-scope stats isolation (incl. /v1/steward/drift) ---
    console.log('[PB1] Scenario 15: HomeOverview stats & drift isolation');
    const homePage = await context.newPage();
    await installHarness(homePage);
    await homePage.addInitScript(() => {
      window.__pb1InstallHold('home_a_drift', '/v1/steward/drift');
      window.__pb1InstallHold('home_a_claims', '/v1/claims/lifecycle-summary');
    });
    const hAuth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const hTokA = hAuth.access_token || hAuth.token;
    await homePage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await homePage.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: hTokA, usr: hAuth.user, orgs: hAuth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await homePage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await homePage.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'home_a_drift') &&
        window.__pb1Pending.some((p) => p.id === 'home_a_claims'),
      undefined,
      { timeout: 10000 }
    );
    await homePage.evaluate(() => {
      window.__pb1ResolveHeld('home_a_drift', 200, {
        freshness_index_pct: 88,
        decayed_claims_count: 1,
        decayed_claims: [{ claim_id: 'hc-a', claim_text: 'PB1_HOME_A_DRIFT_SENTINEL', age_days: 42 }],
      });
      window.__pb1ResolveHeld('home_a_claims', 200, {
        total_claims: 8888,
        approved_claims: 8888,
        review_queued_claims: 0,
        rejected_claims: 0,
        average_trust_score: 99,
      });
    });
    await homePage.getByText('PB1_HOME_A_DRIFT_SENTINEL').first().waitFor({ state: 'visible', timeout: 8000 });
    const sawHomeASentinel = (await homePage.evaluate(() => document.body.innerText)).includes('PB1_HOME_A_DRIFT_SENTINEL');
    // Switch Org A -> Org B while holding Org B drift (delayed JSON parse!) & claims to 403!
    await homePage.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallJsonHold('home_b_drift_json', '/v1/steward/drift');
      window.__pb1InstallHold('home_b_claims_403', '/v1/claims/lifecycle-summary');
    });
    await homePage.locator('button[title^="PB1 "]').first().click();
    await homePage.locator(`button:has-text("${ORG_B_NAME}"), div[role="menuitem"]:has-text("${ORG_B_NAME}")`).first().click();
    await homePage.waitForFunction(
      () =>
        window.__pb1Pending.some((p) => p.id === 'home_b_claims_403') &&
        window.__pb1JsonPending.some((p) => p.id === 'home_b_drift_json'),
      undefined,
      { timeout: 10000 }
    );
    const homePendingB = await homePage.evaluate(() => document.body.innerText);
    const homeLeakedPendingB = homePendingB.includes('PB1_HOME_A_DRIFT_SENTINEL') || homePendingB.includes('8888');
    await homePage.evaluate(() => window.__pb1ResolveHeld('home_b_claims_403', 403, { detail: 'Denied' }));
    await homePage.evaluate(() => window.__pb1ResolveHeldJson('home_b_drift_json', {
      freshness_index_pct: 50,
      decayed_claims_count: 1,
      decayed_claims: [{ claim_id: 'hc-b', claim_text: 'PB1_HOME_B_DRIFT_SENTINEL', age_days: 5 }],
    }));
    await homePage.getByText('PB1_HOME_B_DRIFT_SENTINEL').first().waitFor({ state: 'visible', timeout: 8000 });
    const homeAfterB = await homePage.evaluate(() => document.body.innerText);
    const homeLeakedAfterB = homeAfterB.includes('PB1_HOME_A_DRIFT_SENTINEL') || homeAfterB.includes('8888');
    await homePage.screenshot({ path: path.join(OUT_DIR, '11_home_overview_org_b_isolated.png') });
    await homePage.close();
    report.scenarios.home_overview_scope_isolation = {
      passed: sawHomeASentinel && !homeLeakedPendingB && !homeLeakedAfterB && homeAfterB.includes('PB1_HOME_B_DRIFT_SENTINEL'),
      saw_org_a_drift_sentinel: sawHomeASentinel,
      leaked_while_org_b_pending: homeLeakedPendingB,
      leaked_after_org_b_resolved: homeLeakedAfterB,
      positive_control_org_b_drift: homeAfterB.includes('PB1_HOME_B_DRIFT_SENTINEL'),
    };

    // --- 16. UserProfileStudio cross-user draft & stale mutation isolation ---
    console.log('[PB1] Scenario 16: UserProfileStudio draft & mutation isolation');
    const profCtx = await browser.newContext();
    const profPage = await profCtx.newPage();
    const profSender = await profCtx.newPage();
    await profSender.route(`${FRONTEND_URL}/**`, (route) => {
      if (route.request().resourceType() === 'document') {
        return route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body>sender</body></html>' });
      }
      return route.abort();
    });
    const pAuth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const pTokA = pAuth.access_token || pAuth.token;
    const pUserA = { ...pAuth.user, name: 'PB1_PROF_USER_A' };
    await profPage.addInitScript((initialUser) => {
      window.__pb1MockMeUser = initialUser;
      const baseFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        if (u.includes('/v1/auth/me')) {
          return Promise.resolve(new Response(JSON.stringify(window.__pb1MockMeUser), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }));
        }
        return baseFetch(input, init);
      };
    }, pUserA);
    await installHarness(profPage);
    await profSender.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await profPage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await profPage.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: pTokA, usr: pUserA, orgs: pAuth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await profPage.goto(`${FRONTEND_URL}/profile`, { waitUntil: 'domcontentloaded' });
    try {
      await profPage.getByText('PB1_PROF_USER_A').first().waitFor({ state: 'visible', timeout: 10000 });
    } catch (e) {
      const diag = await profPage.evaluate(() => ({
        url: window.location.href,
        hasTok: Boolean(localStorage.getItem('ctl_token')),
        storedUser: localStorage.getItem('ctl_user'),
        text: (document.body.innerText || '').slice(0, 600),
      }));
      console.error('[PB1] S16 boot diag:', JSON.stringify(diag));
      throw e;
    }
    await profPage.evaluate((uidA) => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('prof_patch_hold', `/v1/users/${uidA}`);
    }, pAuth.user.id);
    const nameInput = profPage.locator('input[placeholder="e.g. John Doe"]').first();
    const sawUserAInput = (await nameInput.inputValue()) === 'PB1_PROF_USER_A';
    // Start saving User A profile and hold PATCH pending.
    console.log('[PB1] Scenario 16a: clicking Save Profile Changes for User A, sawUserAInput=' + sawUserAInput);
    await profPage.locator('button:has-text("Save Profile Changes")').first().click();
    await profPage.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'prof_patch_hold'), undefined, { timeout: 8000 });
    console.log('[PB1] Scenario 16b: prof_patch_hold captured');
    // Replace session with User B (same org!) via cross-tab BroadcastChannel while PATCH A is pending.
    const pAuthB = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const pTokB = pAuthB.access_token || pAuthB.token;
    const pUserB = { ...pAuthB.user, id: '00000000-0000-0000-0000-00000000p102', name: 'PB1_PROF_USER_B' };
    await profPage.evaluate((usrB) => {
      window.__pb1MockMeUser = usrB;
    }, pUserB);
    await profSender.evaluate(({ tok, usr, orgs, orgId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({
        type: 'AUTH_LOGIN',
        sourceTabId: 'prof-sender-tab',
        payload: {
          token: tok,
          user: usr,
          organization: orgs.find((o) => o.id === orgId) || orgs[0],
          myOrganizations: orgs,
        },
      });
      bc.close();
    }, { tok: pTokB, usr: pUserB, orgs: pAuth.organizations, orgId: ORG_A_ID });
    await profPage.getByText('PB1_PROF_USER_B').first().waitFor({ state: 'visible', timeout: 8000 });
    console.log('[PB1] Scenario 16c: User B rendered');
    const profUserBInputs = await profPage.evaluate(() =>
      Array.from(document.querySelectorAll('input')).map((el) => el.value)
    );
    const leakedUserAInForm = profUserBInputs.some((v) => v.includes('PB1_PROF_USER_A'));
    // Resolve stale PATCH A -> MUST NOT show success toast or overwrite User B!
    const stalePatchDel = await profPage.evaluate(() =>
      window.__pb1ResolveHeld('prof_patch_hold', 200, { id: 'old', name: 'PB1_PROF_USER_A' })
    );
    await profPage.waitForTimeout(300);
    const postStaleText = await profPage.evaluate(() => document.body.innerText);
    const storedAfterStale = await profPage.evaluate(() => JSON.parse(localStorage.getItem('ctl_user') || '{}'));
    // Negative control: User B save returning 500 MUST show error & NOT update ctl_user!
    await profPage.evaluate((uidB) => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('prof_b_fail_500', `/v1/users/${uidB}`);
    }, pUserB.id);
    const bInput = profPage.locator('input[placeholder="e.g. John Doe"]').first();
    await bInput.fill('PB1_USER_B_SHOULD_NOT_PERSIST');
    await profPage.locator('button:has-text("Save Profile Changes")').first().click();
    console.log('[PB1] Scenario 16d: waiting for prof_b_fail_500');
    await profPage.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'prof_b_fail_500'), undefined, { timeout: 8000 });
    await profPage.evaluate(() => window.__pb1ResolveHeld('prof_b_fail_500', 500, { detail: 'Simulated save failure' }));
    await profPage.getByText(/Simulated save failure|Failed to save/i).first().waitFor({ state: 'visible', timeout: 8000 });
    const storedAfterFail = await profPage.evaluate(() => JSON.parse(localStorage.getItem('ctl_user') || '{}'));
    await profPage.screenshot({ path: path.join(OUT_DIR, '12_profile_studio_isolated.png') });
    await profPage.close();
    await profSender.close();
    await profCtx.close();
    report.scenarios.user_profile_studio_scope_and_mutation_isolation = {
      passed:
        sawUserAInput &&
        !leakedUserAInForm &&
        stalePatchDel &&
        !postStaleText.includes('Profile information successfully updated!') &&
        storedAfterStale.name === 'PB1_PROF_USER_B' &&
        storedAfterFail.name === 'PB1_PROF_USER_B',
      saw_user_a_input: sawUserAInput,
      leaked_user_a_in_user_b_form: leakedUserAInForm,
      stale_patch_delivered: stalePatchDel,
      stale_success_toast_shown: postStaleText.includes('Profile information successfully updated!'),
      user_b_preserved_after_stale_patch: storedAfterStale.name === 'PB1_PROF_USER_B',
      user_b_preserved_after_failed_500: storedAfterFail.name === 'PB1_PROF_USER_B',
    };

    // --- 17. C2 Real Backend: Serialized same-membership switch(B) -> switch(B) keeps final token valid ---
    console.log('[PB1] Scenario 17: C2 real-backend same-membership serialized switch');
    const rsCtx = await browser.newContext();
    const realSwPage = await rsCtx.newPage();
    await installHarness(realSwPage);
    const rsAuth = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const rsTokA = rsAuth.access_token || rsAuth.token;
    await realSwPage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await realSwPage.evaluate(({ tok, usr, orgs, orgId, wsId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      localStorage.setItem('ctl_my_orgs', JSON.stringify(orgs));
      localStorage.setItem('context_layer_active_org_id', orgId);
      localStorage.setItem('trulin_active_workspace_id', wsId);
    }, { tok: rsTokA, usr: rsAuth.user, orgs: rsAuth.organizations, orgId: ORG_A_ID, wsId: WS_A1 });
    await realSwPage.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await realSwPage.waitForSelector('button[title^="PB1 "]', { timeout: 10000 });
    // Real backend call #1 -> Org B
    await realSwPage.locator('button[title^="PB1 "]').first().click();
    await realSwPage.locator(`.dropdown-menu-animated button:has-text("${ORG_B_NAME}")`).first().click();
    await realSwPage.waitForFunction(
      ({ bId, prevTok }) => {
        const cur = localStorage.getItem('ctl_token');
        return localStorage.getItem('context_layer_active_org_id') === bId && cur && cur !== prevTok;
      },
      { bId: ORG_B_ID, prevTok: rsTokA },
      { timeout: 10000 }
    );
    await realSwPage.waitForTimeout(300);
    const realTok1 = await realSwPage.evaluate(() => localStorage.getItem('ctl_token'));
    // Real backend call #2 -> Org B again (same membership row!)
    await realSwPage.locator('button[title^="PB1 "]').first().click();
    await realSwPage.locator(`.dropdown-menu-animated button:has-text("${ORG_B_NAME}")`).first().click();
    await realSwPage.waitForFunction(
      (prevTok) => {
        const cur = localStorage.getItem('ctl_token');
        return cur && cur !== prevTok;
      },
      realTok1,
      { timeout: 10000 }
    );
    const realTok2 = await realSwPage.evaluate(() => localStorage.getItem('ctl_token'));
    const rWin = await fetch(`${API_URL}/v1/auth/me`, { headers: { Authorization: `Bearer ${realTok2}` } });
    const rLose = await fetch(`${API_URL}/v1/auth/me`, { headers: { Authorization: `Bearer ${realTok1}` } });
    const authChecks = { winStatus: rWin.status, loseStatus: rLose.status, loseText: await rLose.text() };
    await realSwPage.close();
    await rsCtx.close();
    report.scenarios.c2_same_membership_serialized_real_backend = {
      passed:
        realTok1 !== realTok2 &&
        authChecks.winStatus === 200 &&
        authChecks.loseStatus === 401 &&
        authChecks.loseText.includes('SESSION_SUPERSEDED'),
      winner_auth_me_status: authChecks.winStatus,
      superseded_auth_me_status: authChecks.loseStatus,
      superseded_reason_match: authChecks.loseText.includes('SESSION_SUPERSEDED'),
    };

    // --- 18. Setup wizard token handoff (real backend) + stale setup vs newer login & logout ---
    console.log('[PB1] Scenario 18: Setup wizard token handoff & stale rejection');
    const apiRegister = async (tag) => {
      const r = await fetch(`${API_URL}/v1/auth/register`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: `PB1 Setup Admin ${tag}`,
          email: `pb1-setup-${tag}-${Date.now()}@example.com`,
          password: 'TestPass-Setup-123!',
          organization_name: `PB1 Setup Org ${tag}`,
        }),
      });
      if (!r.ok) throw new Error(`Register HTTP ${r.status}: ${await r.text()}`);
      return r.json();
    };
    const walkWizardToStep4 = async (page, orgTitle, inviteEmail = null) => {
      await page.locator('input[placeholder="Enter enterprise organization name..."]').first().waitFor({ state: 'visible', timeout: 10000 });
      await page.locator('input[placeholder="Enter enterprise organization name..."]').first().fill(orgTitle);
      await page.locator('button:has-text("Continue")').first().click();
      if (inviteEmail) {
        await page.locator('input[placeholder="Full Name"]').first().waitFor({ state: 'visible', timeout: 8000 });
        await page.locator('input[placeholder="Full Name"]').first().fill('PB1 Invited Reviewer');
        await page.locator('input[placeholder="colleague@domain.com *"]').first().fill(inviteEmail);
        await page.locator('select').filter({ hasText: 'Lead Risk Auditor' }).first().selectOption('reviewer');
        await page.locator('button[type="submit"]:has-text("Add")').first().click();
        await page.getByText(inviteEmail).first().waitFor({ state: 'visible', timeout: 8000 });
      }
      await page.locator('button:has-text("Continue")').first().click();
      await page.locator('button:has-text("Continue")').first().click();
      await page.locator('button:has-text("Complete Setup & Launch")').first().waitFor({ state: 'visible', timeout: 8000 });
    };

    // Part A: Real backend completion keeps access_token & refresh_token valid across Step 5 & Launch,
    // AND creates a genuinely pending, inspectable, non-premature invitation.
    const setupRegA = await apiRegister('real');
    const setupInviteEmailA = `pb1-wiz-inv-${Date.now()}@example.com`;
    const setupOrgIdA = setupRegA.user.organization_id;
    const setupCtxA = await browser.newContext();
    const setupPageA = await setupCtxA.newPage();
    await setupPageA.addInitScript((regPayload) => {
      const baseFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        if (u.includes('/v1/auth/sso/callback')) {
          return Promise.resolve(new Response(JSON.stringify(regPayload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }));
        }
        return baseFetch(input, init);
      };
    }, setupRegA);
    await installHarness(setupPageA);
    await setupPageA.goto(`${FRONTEND_URL}/auth/callback?code=pb1-setup-real&state=pb1-state`, { waitUntil: 'domcontentloaded' });
    await walkWizardToStep4(setupPageA, 'PB1 Setup Completed Real', setupInviteEmailA);
    const setupTokBefore = await setupPageA.evaluate(() => localStorage.getItem('ctl_token'));
    const setupRefBefore = await setupPageA.evaluate(() => localStorage.getItem('ctl_refresh_token'));
    await setupPageA.locator('button:has-text("Complete Setup & Launch")').first().click();
    await setupPageA.locator('button:has-text("Launch Workspace Now")').first().waitFor({ state: 'visible', timeout: 10000 });
    const setupTokAfter = await setupPageA.evaluate(() => localStorage.getItem('ctl_token'));
    const setupRefAfter = await setupPageA.evaluate(() => localStorage.getItem('ctl_refresh_token'));
    const meNewSetup = await fetch(`${API_URL}/v1/auth/me`, { headers: { Authorization: `Bearer ${setupTokAfter}` } });
    const meOldSetup = await fetch(`${API_URL}/v1/auth/me`, { headers: { Authorization: `Bearer ${setupTokBefore}` } });
    const meOldSetupText = await meOldSetup.text();
    const refreshAfterRes = await fetch(`${API_URL}/v1/auth/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: setupRefAfter }),
    });
    const setupInvitesRes = await fetch(`${API_URL}/v1/organizations/${setupOrgIdA}/invites`, {
      headers: { Authorization: `Bearer ${setupTokAfter}` },
    });
    const setupInvites = setupInvitesRes.ok ? await setupInvitesRes.json() : [];
    const createdSetupInvite = setupInvites.find((i) => i.email === setupInviteEmailA) || null;
    const inspectSetupRes = createdSetupInvite
      ? await fetch(`${API_URL}/v1/organizations/invites/inspect?token=${encodeURIComponent(createdSetupInvite.token)}`)
      : { ok: false, status: 0, json: async () => ({}) };
    const inspectSetupBody = inspectSetupRes.ok ? await inspectSetupRes.json() : {};
    const setupMembersRes = await fetch(`${API_URL}/v1/organizations/${setupOrgIdA}/members`, {
      headers: { Authorization: `Bearer ${setupTokAfter}` },
    });
    const setupMembers = setupMembersRes.ok ? await setupMembersRes.json() : [];
    const invitePendingAndInspectable =
      Boolean(createdSetupInvite) &&
      createdSetupInvite.status === 'pending' &&
      createdSetupInvite.role === 'reviewer' &&
      inspectSetupRes.status === 200 &&
      inspectSetupBody.is_expired === false &&
      !setupMembers.some((m) => (m.email || '').toLowerCase() === setupInviteEmailA);
    await setupPageA.locator('button:has-text("Launch Workspace Now")').first().click();
    await setupPageA.waitForTimeout(400);
    const tokAfterLaunch = await setupPageA.evaluate(() => localStorage.getItem('ctl_token'));
    const bodyAfterLaunch = await setupPageA.evaluate(() => document.body.innerText);
    const stayedAuthenticatedAfterLaunch =
      tokAfterLaunch === setupTokAfter && !bodyAfterLaunch.includes('Sign in to Trulin');
    await setupPageA.screenshot({ path: path.join(OUT_DIR, '13_setup_wizard_completed_authenticated.png') });
    await setupPageA.close();
    await setupCtxA.close();

    // Part B: Stale setup response cannot overwrite a newer cross-tab login.
    const setupRegB = await apiRegister('stale');
    const setupCtxB = await browser.newContext();
    const setupPageB = await setupCtxB.newPage();
    const setupSenderB = await setupCtxB.newPage();
    await setupSenderB.route(`${FRONTEND_URL}/**`, (route) => {
      if (route.request().resourceType() === 'document') {
        return route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body>sender</body></html>' });
      }
      return route.abort();
    });
    await setupPageB.addInitScript((regPayload) => {
      window.__pb1SetupCallbackPayload = regPayload;
      window.__pb1SetupMockMe = null;
      const baseFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        if (u.includes('/v1/auth/sso/callback')) {
          return Promise.resolve(new Response(JSON.stringify(window.__pb1SetupCallbackPayload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }));
        }
        if (window.__pb1SetupMockMe && u.includes('/v1/auth/me')) {
          return Promise.resolve(new Response(JSON.stringify(window.__pb1SetupMockMe), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }));
        }
        return baseFetch(input, init);
      };
    }, setupRegB);
    await installHarness(setupPageB);
    await setupSenderB.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await setupPageB.goto(`${FRONTEND_URL}/auth/callback?code=pb1-setup-stale&state=pb1-state`, { waitUntil: 'domcontentloaded' });
    await walkWizardToStep4(setupPageB, 'PB1 Stale Setup Org');
    await setupPageB.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('setup_stale_hold', '/v1/organizations/setup-wizard');
    });
    await setupPageB.locator('button:has-text("Complete Setup & Launch")').first().click();
    await setupPageB.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'setup_stale_hold'), undefined, { timeout: 8000 });
    const newerAuthB = await apiLogin(EMAIL, PASSWORD, ORG_A_ID);
    const tokNewerB = newerAuthB.access_token || newerAuthB.token;
    const usrNewerB = { ...newerAuthB.user, name: 'PB1_SETUP_NEWER_USER' };
    await setupPageB.evaluate((u) => { window.__pb1SetupMockMe = u; }, usrNewerB);
    await setupSenderB.evaluate(({ tok, usr, orgs, orgId }) => {
      localStorage.setItem('ctl_token', tok);
      localStorage.setItem('ctl_user', JSON.stringify(usr));
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({
        type: 'AUTH_LOGIN',
        sourceTabId: 'setup-newer-sender',
        payload: {
          token: tok,
          user: usr,
          organization: orgs.find((o) => o.id === orgId) || orgs[0],
          myOrganizations: orgs,
        },
      });
      bc.close();
    }, { tok: tokNewerB, usr: usrNewerB, orgs: newerAuthB.organizations, orgId: ORG_A_ID });
    await setupPageB.waitForFunction((t) => localStorage.getItem('ctl_token') === t, tokNewerB, { timeout: 8000 });
    const staleSetupDel = await setupPageB.evaluate(() =>
      window.__pb1ResolveHeld('setup_stale_hold', 200, {
        organization: { id: '00000000-0000-0000-0000-00000000s901', name: 'PB1_STALE_ORG', slug: 'pb1-stale', setup_completed: true },
        status: { organization_id: '00000000-0000-0000-0000-00000000s901', setup_completed: true, progress_pct: 100, steps: [], next_recommended_step: null },
        access_token: 'pb1-synthetic-stale-setup-token',
        refresh_token: 'pb1-synthetic-stale-setup-refresh',
        mcp_api_key: 'ctl_live_stale',
        message: 'Stale setup',
      })
    );
    await setupPageB.waitForTimeout(300);
    const staleSetupOutcome = await setupPageB.evaluate(() => ({
      tok: localStorage.getItem('ctl_token'),
      usr: JSON.parse(localStorage.getItem('ctl_user') || '{}'),
      text: document.body.innerText,
    }));
    await setupPageB.close();
    await setupSenderB.close();
    await setupCtxB.close();

    // Part C: Stale setup response cannot revive a logged-out session.
    const setupRegC = await apiRegister('logout');
    const setupCtxC = await browser.newContext();
    const setupPageC = await setupCtxC.newPage();
    const setupSenderC = await setupCtxC.newPage();
    await setupSenderC.route(`${FRONTEND_URL}/**`, (route) => {
      if (route.request().resourceType() === 'document') {
        return route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body>sender</body></html>' });
      }
      return route.abort();
    });
    await setupPageC.addInitScript((regPayload) => {
      const baseFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const u = typeof input === 'string' ? input : (input?.url || '');
        if (u.includes('/v1/auth/sso/callback')) {
          return Promise.resolve(new Response(JSON.stringify(regPayload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }));
        }
        return baseFetch(input, init);
      };
    }, setupRegC);
    await installHarness(setupPageC);
    await setupSenderC.goto(FRONTEND_URL, { waitUntil: 'domcontentloaded' });
    await setupPageC.goto(`${FRONTEND_URL}/auth/callback?code=pb1-setup-logout&state=pb1-state`, { waitUntil: 'domcontentloaded' });
    await walkWizardToStep4(setupPageC, 'PB1 Zombie Setup Org');
    await setupPageC.evaluate(() => {
      window.__pb1ClearHolds();
      window.__pb1InstallHold('setup_logout_hold', '/v1/organizations/setup-wizard');
    });
    await setupPageC.locator('button:has-text("Complete Setup & Launch")').first().click();
    await setupPageC.waitForFunction(() => window.__pb1Pending.some((p) => p.id === 'setup_logout_hold'), undefined, { timeout: 8000 });
    await setupSenderC.evaluate(() => {
      localStorage.removeItem('ctl_token');
      localStorage.removeItem('ctl_refresh_token');
      const bc = new BroadcastChannel('ctl_sync_channel');
      bc.postMessage({ type: 'AUTH_LOGOUT', sourceTabId: 'setup-logout-sender' });
      bc.close();
    });
    await setupPageC.waitForFunction(() => localStorage.getItem('ctl_token') === null, undefined, { timeout: 8000 });
    const logoutSetupDel = await setupPageC.evaluate(() =>
      window.__pb1ResolveHeld('setup_logout_hold', 200, {
        organization: { id: '00000000-0000-0000-0000-00000000s902', name: 'PB1_ZOMBIE_ORG', slug: 'pb1-zombie', setup_completed: true },
        status: { organization_id: '00000000-0000-0000-0000-00000000s902', setup_completed: true, progress_pct: 100, steps: [], next_recommended_step: null },
        access_token: 'pb1-synthetic-zombie-setup-token',
        refresh_token: 'pb1-synthetic-zombie-setup-refresh',
        mcp_api_key: 'ctl_live_zombie',
        message: 'Zombie setup',
      })
    );
    await setupPageC.waitForTimeout(300);
    const logoutSetupOutcome = await setupPageC.evaluate(() => ({
      tok: localStorage.getItem('ctl_token'),
      text: document.body.innerText,
    }));
    await setupPageC.close();
    await setupSenderC.close();
    await setupCtxC.close();

    report.scenarios.setup_wizard_token_handoff_and_stale_rejection = {
      passed:
        setupTokAfter !== setupTokBefore &&
        setupRefAfter !== setupRefBefore &&
        meNewSetup.status === 200 &&
        meOldSetup.status === 401 &&
        meOldSetupText.includes('SESSION_SUPERSEDED') &&
        refreshAfterRes.status === 200 &&
        invitePendingAndInspectable &&
        stayedAuthenticatedAfterLaunch &&
        staleSetupDel &&
        staleSetupOutcome.tok === tokNewerB &&
        staleSetupOutcome.usr.name === 'PB1_SETUP_NEWER_USER' &&
        !staleSetupOutcome.text.includes('PB1_STALE_ORG') &&
        logoutSetupDel &&
        logoutSetupOutcome.tok === null &&
        logoutSetupOutcome.text.includes('Sign in to Trulin'),
      token_rotated: setupTokAfter !== setupTokBefore,
      refresh_token_rotated: setupRefAfter !== setupRefBefore,
      new_token_auth_me_status: meNewSetup.status,
      old_token_auth_me_status: meOldSetup.status,
      old_token_superseded: meOldSetupText.includes('SESSION_SUPERSEDED'),
      new_refresh_status: refreshAfterRes.status,
      invite_pending_and_inspectable: invitePendingAndInspectable,
      stayed_authenticated_after_launch: stayedAuthenticatedAfterLaunch,
      stale_setup_delivered: staleSetupDel,
      newer_login_preserved: staleSetupOutcome.tok === tokNewerB && staleSetupOutcome.usr.name === 'PB1_SETUP_NEWER_USER',
      stale_org_suppressed: !staleSetupOutcome.text.includes('PB1_STALE_ORG'),
      logout_setup_delivered: logoutSetupDel,
      logout_not_revived: logoutSetupOutcome.tok === null && logoutSetupOutcome.text.includes('Sign in to Trulin'),
    };

    report.all_passed =
      Object.values(report.scenarios).every((s) => s.passed) &&
      report.page_errors.length === 0 &&
      report.console_errors_unexpected.length === 0 &&
      report.http_5xx.length === 0;
    fs.writeFileSync(path.join(OUT_DIR, 'pb1-multiorg-report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({
      all_passed: report.all_passed,
      scenarios: Object.fromEntries(Object.entries(report.scenarios).map(([k, v]) => [k, v.passed])),
      page_errors: report.page_errors.length,
      unexpected_console_errors: report.console_errors_unexpected.length,
      http_5xx: report.http_5xx.length,
    }, null, 2));
    if (!report.all_passed) process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error('PB1_MULTIORG_E2E_ERROR:', err.message);
  process.exit(1);
});
