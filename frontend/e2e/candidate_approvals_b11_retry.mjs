/**
 * PQ3 B11 Final Component Verification — CandidateApprovalsStudio.jsx
 *
 * Mounts the ACTUAL frontend/src/components/CandidateApprovalsStudio.jsx inside
 * real Chromium via existing Vite (createServer with a virtual mount entry) and
 * @playwright/test, with a narrowly controlled page.route('/v1/**') boundary.
 *
 * This is a COMPONENT test with controlled request failures — distinct from the
 * retained zero-mock full-stack Chrome integration run in
 * verify-artifacts/pq3-contract-closure-20261230/.
 *
 * Zero edits are made to frontend/src/, frontend/index.html, frontend/vite.config.js,
 * frontend/package.json, or frontend/dist/.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, '..');
const repoRoot = path.resolve(frontendDir, '..');
const outDir = path.resolve(repoRoot, process.env.B11_OUT_DIR || 'verify-artifacts/pq3-b11-final-20261230');
const screenshotDir = path.join(outDir, 'screenshots');
fs.mkdirSync(screenshotDir, { recursive: true });

const require = createRequire(import.meta.url);
const { chromium } = require(path.join(frontendDir, 'node_modules/@playwright/test'));

const ORG_ID = 'b11-org-11111111-1111-4111-8111-111111111111';
const WS_ID = 'b11-ws-11111111-1111-4111-8111-111111111111';
const DOC_1_ID = 'b11-doc-11111111-1111-4111-8111-111111111101';
const DOC_2_ID = 'b11-doc-22222222-2222-4222-8222-222222222202';
const TEST_TOKEN = 'b11-synthetic-jwt-token-000000001234';

function makeClaims(prefix, docId, count) {
  return Array.from({ length: count }, (_, i) => {
    const padded = String(i).padStart(3, '0');
    const id = `${prefix}-${padded}`;
    return {
      id,
      document_id: docId,
      claim_text: `Deterministic verification policy record [${id}] requires audited evidence.`,
      subject: `Policy ${padded}`,
      predicate: 'requires',
      object: `Audited evidence ${padded}`,
      status: 'candidate',
      effective_trust_score: 0.85,
      confidence: 0.85,
      page_number: (i % 10) + 1,
      claim_type: 'policy_requirement',
      evidence: [{ evidence_text_span: `Source quote for [${id}].`, locator: { page: (i % 10) + 1, section: 'Controls' } }],
    };
  });
}

/**
 * Shared assertion evaluator used both against live Chromium observations and
 * against mutated synthetic snapshots to demonstrate assertion sensitivity.
 */
function evaluateB11Contract(obs, expected) {
  const failures = [];

  // Step A: initial page 1
  if (obs.stepA.req?.offset !== 0 || obs.stepA.req?.limit !== 51) {
    failures.push(`StepA request mismatch: got offset=${obs.stepA.req?.offset}, limit=${obs.stepA.req?.limit}`);
  }
  if (obs.stepA.displayedIds.length !== 50) {
    failures.push(`StepA row count mismatch: expected 50, got ${obs.stepA.displayedIds.length}`);
  }
  if (JSON.stringify(obs.stepA.displayedIds) !== JSON.stringify(expected.page1Ids)) {
    failures.push('StepA displayed identities do not match expected page 1 IDs');
  }
  if (obs.stepA.displayedIds.some((id) => expected.page2Ids.includes(id))) {
    failures.push('StepA leaked page 2 identities onto page 1');
  }
  if (!/^Page 1\b/.test(obs.stepA.pageStatus || '')) {
    failures.push(`StepA page status mismatch: ${obs.stepA.pageStatus}`);
  }
  if (!obs.stepA.nextEnabled) {
    failures.push('StepA Next control must be enabled');
  }

  // Step B: failed offset 50 request
  if (obs.stepB.req?.offset !== 50 || obs.stepB.req?.limit !== 51) {
    failures.push(`StepB request mismatch: got offset=${obs.stepB.req?.offset}, limit=${obs.stepB.req?.limit}`);
  }
  if (obs.stepB.req?.status !== 503) {
    failures.push(`StepB expected HTTP 503 failure, got ${obs.stepB.req?.status}`);
  }

  // Step C: failure preserves page 1 rows & page index, surfaces error + Retry, stops loading
  if (obs.stepC.displayedIds.length !== 50) {
    failures.push(`StepC row count after failure must stay 50, got ${obs.stepC.displayedIds.length}`);
  }
  if (JSON.stringify(obs.stepC.displayedIds) !== JSON.stringify(expected.page1Ids)) {
    failures.push('StepC failed request altered or cleared page 1 record identities');
  }
  if (!/^Page 1\b/.test(obs.stepC.pageStatus || '')) {
    failures.push(`StepC failed request advanced or changed page index: ${obs.stepC.pageStatus}`);
  }
  if (obs.stepC.displayedIds.some((id) => expected.page2Ids.includes(id))) {
    failures.push('StepC displayed failed-page records');
  }
  if (!obs.stepC.errorVisible || !/503/.test(obs.stepC.errorText || '')) {
    failures.push(`StepC honest error state missing: visible=${obs.stepC.errorVisible}, text=${obs.stepC.errorText}`);
  }
  if (!obs.stepC.retryVisible || !obs.stepC.retryEnabled) {
    failures.push(`StepC Retry control unavailable: visible=${obs.stepC.retryVisible}, enabled=${obs.stepC.retryEnabled}`);
  }
  if (obs.stepC.loadingVisible) {
    failures.push('StepC component remained stuck in loading state');
  }

  // Step D: retry targets exact failed offset 50, limit 51, org & filter preserved
  if (obs.stepD.req?.offset !== 50 || obs.stepD.req?.limit !== 51) {
    failures.push(`StepD retry request targeted wrong offset/limit: offset=${obs.stepD.req?.offset}, limit=${obs.stepD.req?.limit}`);
  }
  if (obs.stepD.req?.organizationId !== expected.orgId) {
    failures.push(`StepD organization_id mismatch: got ${obs.stepD.req?.organizationId}`);
  }
  if ((obs.stepD.req?.documentId || null) !== (expected.documentId || null)) {
    failures.push(`StepD document_id filter mismatch: expected ${expected.documentId}, got ${obs.stepD.req?.documentId}`);
  }
  if (obs.stepD.req?.hasAuthHeader !== true) {
    failures.push('StepD missing Authorization header');
  }
  if (obs.stepD.req?.status !== 200) {
    failures.push(`StepD expected HTTP 200 on retry, got ${obs.stepD.req?.status}`);
  }

  // Step E: page 2 transition after retry success
  if (obs.stepE.displayedIds.length !== expected.page2Ids.length) {
    failures.push(`StepE row count mismatch: expected ${expected.page2Ids.length}, got ${obs.stepE.displayedIds.length}`);
  }
  if (JSON.stringify(obs.stepE.displayedIds) !== JSON.stringify(expected.page2Ids)) {
    failures.push('StepE displayed identities do not match page 2 response');
  }
  if (obs.stepE.displayedIds.some((id) => expected.page1Ids.includes(id))) {
    failures.push('StepE retained stale page 1 identities after retry success');
  }
  if (!/^Page 2\b/.test(obs.stepE.pageStatus || '')) {
    failures.push(`StepE page index did not advance to Page 2: ${obs.stepE.pageStatus}`);
  }
  if (obs.stepE.errorVisible) {
    failures.push('StepE error state did not clear after retry success');
  }
  if (obs.stepE.loadingVisible) {
    failures.push('StepE loading state did not clear after retry success');
  }
  if (!obs.stepE.prevEnabled || obs.stepE.nextEnabled) {
    failures.push(`StepE nav buttons mismatch: prevEnabled=${obs.stepE.prevEnabled}, nextEnabled=${obs.stepE.nextEnabled}`);
  }

  return failures;
}

function runAssertionSensitivityChecks(validObs, expected) {
  const cases = [
    {
      name: 'mutation_1_failed_request_advances_page_index',
      mutate: (o) => ({ ...o, stepC: { ...o.stepC, pageStatus: 'Page 2 · 51–62 of 62' } }),
      expectedFragment: 'advanced or changed page index',
    },
    {
      name: 'mutation_2_failed_request_clears_rows',
      mutate: (o) => ({ ...o, stepC: { ...o.stepC, displayedIds: [] } }),
      expectedFragment: 'must stay 50',
    },
    {
      name: 'mutation_3_retry_skips_to_offset_100',
      mutate: (o) => ({ ...o, stepD: { ...o.stepD, req: { ...o.stepD.req, offset: 100 } } }),
      expectedFragment: 'wrong offset/limit: offset=100',
    },
    {
      name: 'mutation_4_retry_restarts_at_offset_0',
      mutate: (o) => ({ ...o, stepD: { ...o.stepD, req: { ...o.stepD.req, offset: 0 } } }),
      expectedFragment: 'wrong offset/limit: offset=0',
    },
    {
      name: 'mutation_5_retry_success_keeps_page1_rows',
      mutate: (o) => ({ ...o, stepE: { ...o.stepE, displayedIds: expected.page1Ids } }),
      expectedFragment: 'do not match page 2 response',
    },
    {
      name: 'mutation_6_retry_drops_document_filter',
      mutate: (o) => ({ ...o, stepD: { ...o.stepD, req: { ...o.stepD.req, documentId: null } } }),
      expectedFragment: 'document_id filter mismatch',
    },
  ];

  // Ensure baseline passes 0 failures first
  const baseFailures = evaluateB11Contract(validObs, expected);
  assert.deepEqual(baseFailures, [], 'Baseline observation must satisfy contract');

  const results = [];
  for (const c of cases) {
    const mutated = c.mutate(structuredClone(validObs));
    const localExpected = c.name === 'mutation_6_retry_drops_document_filter'
      ? { ...expected, documentId: DOC_2_ID }
      : expected;
    const failures = evaluateB11Contract(mutated, localExpected);
    const caught = failures.some((f) => f.includes(c.expectedFragment));
    assert.equal(caught, true, `Sensitivity check ${c.name} failed to catch mutation; failures=${JSON.stringify(failures)}`);
    results.push({ name: c.name, caught: true, failureMessages: failures });
  }
  return results;
}

async function createVirtualHarnessServer() {
  const virtualEntryId = path.join(frontendDir, '__b11_virtual_entry__.js').replace(/\\/g, '/');
  const htmlContent = `<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>B11 CandidateApprovalsStudio Component Harness</title>
  </head>
  <body style="margin:0;padding:16px;background:#F8FAFC;font-family:system-ui,-apple-system,sans-serif;">
    <div id="root"></div>
    <script type="module" src="/__b11_virtual_entry__.js"></script>
  </body>
</html>`;

  const entryModule = `
import React from 'react';
import { createRoot } from 'react-dom/client';
import CandidateApprovalsStudio from '/src/components/CandidateApprovalsStudio.jsx';

const params = new URLSearchParams(window.location.search);
const initialDocId = params.get('doc') || null;
const workspaceId = params.get('ws') || '${WS_ID}';
const orgId = params.get('org') || '${ORG_ID}';

window.trulinWorkspaceId = workspaceId;
window.__b11Toasts = [];
window.__b11MountProps = { orgId, workspaceId, initialDocId };

const root = createRoot(document.getElementById('root'));
root.render(
  React.createElement(CandidateApprovalsStudio, {
    activeOrg: { id: orgId, name: 'B11 Test Organization' },
    activeWorkspace: { id: workspaceId, name: 'B11 Test Workspace' },
    token: '${TEST_TOKEN}',
    user: { id: 'b11-user-1', email: 'b11-reviewer@example.test', role: 'admin' },
    initialDocId,
    showToast: (msg, kind) => { window.__b11Toasts.push({ msg, kind }); },
    onNavigateToDocument: () => {},
  })
);
`;

  const cacheDir = path.join(os.tmpdir(), 'trulin-b11-vite-cache');
  const server = await createServer({
    root: frontendDir,
    configFile: false,
    cacheDir,
    logLevel: 'error',
    plugins: [
      react(),
      {
        name: 'b11-virtual-harness',
        configureServer(srv) {
          srv.middlewares.use((req, res, next) => {
            if (req.url && req.url.startsWith('/__b11_harness__.html')) {
              res.statusCode = 200;
              res.setHeader('Content-Type', 'text/html; charset=utf-8');
              srv.transformIndexHtml(req.url, htmlContent).then((html) => res.end(html)).catch(next);
              return;
            }
            next();
          });
        },
        resolveId(id) {
          const norm = id.replace(/\\/g, '/');
          if (norm === '/__b11_virtual_entry__.js' || norm === virtualEntryId) return virtualEntryId;
          return null;
        },
        load(id) {
          if (id.replace(/\\/g, '/') === virtualEntryId) return entryModule;
          return null;
        },
      },
    ],
    server: {
      host: '127.0.0.1',
      port: 0,
      hmr: false,
    },
  });

  await server.listen();
  const addr = server.httpServer.address();
  return { server, baseUrl: `http://127.0.0.1:${addr.port}` };
}

async function readDisplayedClaimIds(page, prefix) {
  const re = new RegExp(`\\[(${prefix}-\\d{3})\\]`, 'g');
  return page.evaluate((patternSrc) => {
    const nav = document.querySelector('[data-testid="review-queue-pagination"]');
    if (!nav || !nav.parentElement) return [];
    const scrollArea = nav.previousElementSibling;
    if (!scrollArea) return [];
    const reInner = new RegExp(patternSrc, 'g');
    const seen = [];
    const text = scrollArea.innerText || '';
    let m;
    while ((m = reInner.exec(text)) !== null) {
      if (!seen.includes(m[1])) seen.push(m[1]);
    }
    return seen;
  }, re.source);
}

async function readUiState(page, prefix) {
  const displayedIds = await readDisplayedClaimIds(page, prefix);
  const pageStatus = (await page.locator('[data-testid="review-queue-page-status"]').textContent())?.trim() || '';
  const errorEl = page.locator('[data-testid="review-queue-error"]');
  const errorVisible = await errorEl.isVisible().catch(() => false);
  const errorText = errorVisible ? ((await errorEl.textContent())?.trim() || '') : '';
  const retryBtn = page.getByRole('button', { name: 'Retry' });
  const retryVisible = await retryBtn.isVisible().catch(() => false);
  const retryEnabled = retryVisible ? await retryBtn.isEnabled().catch(() => false) : false;
  const prevBtn = page.getByRole('button', { name: 'Previous' });
  const nextBtn = page.getByRole('button', { name: 'Next' });
  const prevEnabled = await prevBtn.isEnabled().catch(() => false);
  const nextEnabled = await nextBtn.isEnabled().catch(() => false);
  const loadingVisible = await page.getByText('Loading candidate review queue...').isVisible().catch(() => false);
  return {
    displayedIds,
    displayedCount: displayedIds.length,
    pageStatus,
    errorVisible,
    errorText,
    retryVisible,
    retryEnabled,
    prevEnabled,
    nextEnabled,
    loadingVisible,
  };
}

async function runScenario(browser, baseUrl, { name, claims, prefix, documentId, takeScreenshots }) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const consoleErrors = [];
  const pageErrors = [];
  const requestLog = [];
  const unexpectedRequests = [];

  page.on('pageerror', (err) => pageErrors.push(err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      // Expected console.error from CandidateApprovalsStudio catch block during injected 503
      const text = msg.text();
      if (!text.includes('Failed to fetch candidate review queue page') && !text.includes('status of 503')) {
        consoleErrors.push(text);
      }
    }
  });

  let offset50Attempts = 0;

  await page.route('**/v1/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const authHeader = req.headers()['authorization'] || '';

    if (url.pathname === '/v1/review/queue') {
      const offset = Number(url.searchParams.get('offset') ?? '-1');
      const limit = Number(url.searchParams.get('limit') ?? '-1');
      const org = url.searchParams.get('organization_id') || '';
      const doc = url.searchParams.get('document_id') || null;
      const entry = {
        path: url.pathname,
        query: url.search,
        offset,
        limit,
        organizationId: org,
        documentId: doc,
        hasAuthHeader: authHeader === `Bearer ${TEST_TOKEN}`,
        status: null,
        outcome: null,
        rowCountReturned: 0,
      };

      if (offset === 50 && offset50Attempts === 0) {
        offset50Attempts += 1;
        entry.status = 503;
        entry.outcome = 'controlled_failure';
        requestLog.push(entry);
        await route.fulfill({
          status: 503,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Injected B11 transient review queue failure' }),
        });
        return;
      }

      if (offset === 50) {
        entry.outcome = 'retry_success';
      } else {
        entry.outcome = 'success';
      }
      const slice = claims.slice(offset, offset + limit);
      entry.status = 200;
      entry.rowCountReturned = slice.length;
      requestLog.push(entry);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(slice),
      });
      return;
    }

    if (url.pathname === '/v1/review/summary') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          total_queued_for_review: claims.length,
          approved_claims_count: 0,
          rejected_claims_count: 0,
          review_throughput_rate: 0,
        }),
      });
      return;
    }

    if (url.pathname === '/v1/documents') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { id: DOC_1_ID, title: 'B11 Policy Doc 1', file_name: 'b11-doc-1.pdf', folder_id: 'f-1' },
          { id: DOC_2_ID, title: 'B11 Policy Doc 2', file_name: 'b11-doc-2.pdf', folder_id: 'f-1' },
        ]),
      });
      return;
    }

    if (url.pathname === '/v1/folders') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([{ id: 'f-1', name: 'B11 Folder' }]),
      });
      return;
    }

    if (url.pathname.startsWith('/v1/review/patterns') || url.pathname === '/v1/claims') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([]),
      });
      return;
    }

    unexpectedRequests.push(`${req.method()} ${url.pathname}${url.search}`);
    await route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: 'Unexpected test route' }) });
  });

  const qs = new URLSearchParams({ org: ORG_ID, ws: WS_ID });
  if (documentId) qs.set('doc', documentId);
  await page.goto(`${baseUrl}/__b11_harness__.html?${qs.toString()}`, { waitUntil: 'networkidle' });

  // Switch from default Batch Patterns view to Individual Stream view so queue & pagination footer render
  await page.getByRole('button', { name: /Individual Stream/i }).click();
  await page.locator('[data-testid="review-queue-pagination"]').waitFor({ state: 'visible', timeout: 10000 });
  await page.getByText('Loading candidate review queue...').waitFor({ state: 'hidden', timeout: 10000 });

  // Step A: page 1 loaded successfully
  const stepAState = await readUiState(page, prefix);
  if (takeScreenshots) {
    await page.screenshot({ path: path.join(screenshotDir, '01_b11_page1_loaded.png'), fullPage: false });
  }

  // Step B: trigger actual Next control; expect offset=50 limit=51 failure (503)
  const failedRespPromise = page.waitForResponse(
    (r) => new URL(r.url()).pathname === '/v1/review/queue' && new URL(r.url()).searchParams.get('offset') === '50',
    { timeout: 10000 }
  );
  await page.getByRole('button', { name: 'Next' }).click();
  await failedRespPromise;
  await page.locator('[data-testid="review-queue-error"]').waitFor({ state: 'visible', timeout: 10000 });
  await page.getByText('Loading candidate review queue...').waitFor({ state: 'hidden', timeout: 10000 });

  // Step C: inspect settled failure state
  const stepCState = await readUiState(page, prefix);
  if (takeScreenshots) {
    await page.screenshot({ path: path.join(screenshotDir, '02_b11_offset50_failed_preserves_page1.png'), fullPage: false });
  }

  // Step D: trigger actual Retry control; expect offset=50 limit=51 success (200)
  const retryRespPromise = page.waitForResponse(
    (r) => new URL(r.url()).pathname === '/v1/review/queue' && r.status() === 200 && new URL(r.url()).searchParams.get('offset') === '50',
    { timeout: 10000 }
  );
  await page.getByRole('button', { name: 'Retry' }).click();
  await retryRespPromise;
  await page.locator('[data-testid="review-queue-error"]').waitFor({ state: 'hidden', timeout: 10000 });
  await page.getByText('Loading candidate review queue...').waitFor({ state: 'hidden', timeout: 10000 });
  // Wait for Page 2 label update
  await page.locator('[data-testid="review-queue-page-status"]').filter({ hasText: /^Page 2\b/ }).waitFor({ state: 'visible', timeout: 10000 });

  // Step E: inspect settled page 2 state
  const stepEState = await readUiState(page, prefix);
  if (takeScreenshots) {
    await page.screenshot({ path: path.join(screenshotDir, '03_b11_retry_success_page2.png'), fullPage: false });
  }

  const mountProps = await page.evaluate(() => window.__b11MountProps);
  await context.close();

  const expected = {
    orgId: ORG_ID,
    workspaceId: WS_ID,
    documentId: documentId || null,
    page1Ids: claims.slice(0, 50).map((c) => c.id),
    page2Ids: claims.slice(50).map((c) => c.id),
  };

  // For doc-filtered runs, initial mount triggers unfiltered offset=0 before useEffect syncs initialDocId -> filter to the active document's queue requests
  const relevantQueueRequests = documentId
    ? requestLog.filter((r) => r.documentId === documentId)
    : requestLog;

  const observations = {
    stepA: { ...stepAState, req: relevantQueueRequests[0] || null },
    stepB: { req: relevantQueueRequests[1] || null },
    stepC: stepCState,
    stepD: { req: relevantQueueRequests[2] || null },
    stepE: stepEState,
  };

  const failures = evaluateB11Contract(observations, expected);
  assert.equal(pageErrors.length, 0, `${name} pageErrors: ${JSON.stringify(pageErrors)}`);
  assert.equal(consoleErrors.length, 0, `${name} unexpected consoleErrors: ${JSON.stringify(consoleErrors)}`);
  assert.equal(unexpectedRequests.length, 0, `${name} unexpectedRequests: ${JSON.stringify(unexpectedRequests)}`);
  assert.equal(relevantQueueRequests.length, 3, `${name} expected 3 queue requests, got ${JSON.stringify(relevantQueueRequests)}`);
  assert.deepEqual(failures, [], `${name} B11 contract failures: ${JSON.stringify(failures)}`);

  return {
    name,
    mountProps,
    allQueueRequests: requestLog,
    relevantQueueRequests,
    stepA: {
      displayedCount: stepAState.displayedCount,
      firstId: stepAState.displayedIds[0],
      lastId: stepAState.displayedIds[stepAState.displayedIds.length - 1],
      pageStatus: stepAState.pageStatus,
      nextEnabled: stepAState.nextEnabled,
      prevEnabled: stepAState.prevEnabled,
    },
    stepC: {
      displayedCount: stepCState.displayedCount,
      firstId: stepCState.displayedIds[0],
      lastId: stepCState.displayedIds[stepCState.displayedIds.length - 1],
      identitiesUnchangedFromStepA: JSON.stringify(stepCState.displayedIds) === JSON.stringify(stepAState.displayedIds),
      failedPageRecordsDisplayed: stepCState.displayedIds.some((id) => expected.page2Ids.includes(id)),
      pageStatus: stepCState.pageStatus,
      errorVisible: stepCState.errorVisible,
      errorText: stepCState.errorText,
      retryVisible: stepCState.retryVisible,
      retryEnabled: stepCState.retryEnabled,
      loadingVisible: stepCState.loadingVisible,
    },
    stepE: {
      displayedCount: stepEState.displayedCount,
      firstId: stepEState.displayedIds[0],
      lastId: stepEState.displayedIds[stepEState.displayedIds.length - 1],
      matchesPage2Response: JSON.stringify(stepEState.displayedIds) === JSON.stringify(expected.page2Ids),
      stalePage1RecordsRemaining: stepEState.displayedIds.some((id) => expected.page1Ids.includes(id)),
      pageStatus: stepEState.pageStatus,
      errorVisible: stepEState.errorVisible,
      loadingVisible: stepEState.loadingVisible,
      prevEnabled: stepEState.prevEnabled,
      nextEnabled: stepEState.nextEnabled,
    },
    pageErrors,
    consoleErrors,
    unexpectedRequests,
    contractFailures: failures,
    rawObservationsForSensitivity: observations,
    expectedForSensitivity: expected,
    pass: true,
  };
}

async function main() {
  const startedAt = new Date().toISOString();
  const { server, baseUrl } = await createVirtualHarnessServer();
  const executablePath = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
  const browser = await chromium.launch({
    headless: true,
    executablePath,
  });

  try {
    const primary = await runScenario(browser, baseUrl, {
      name: 'primary_unfiltered_offset0_fail50_retry50',
      claims: makeClaims('b11-claim', DOC_1_ID, 62),
      prefix: 'b11-claim',
      documentId: null,
      takeScreenshots: true,
    });

    const filtered = await runScenario(browser, baseUrl, {
      name: 'doc_filtered_offset0_fail50_retry50',
      claims: makeClaims('b11-d2', DOC_2_ID, 57),
      prefix: 'b11-d2',
      documentId: DOC_2_ID,
      takeScreenshots: false,
    });

    const sensitivity = runAssertionSensitivityChecks(
      primary.rawObservationsForSensitivity,
      primary.expectedForSensitivity
    );

    // Clean internal refs before persisting report
    delete primary.rawObservationsForSensitivity;
    delete primary.expectedForSensitivity;
    delete filtered.rawObservationsForSensitivity;
    delete filtered.expectedForSensitivity;

    const report = {
      suite: 'PQ3 B11 Final Component Verification',
      component: 'frontend/src/components/CandidateApprovalsStudio.jsx',
      test_type: 'component_test_with_controlled_request_boundary',
      distinct_from_zero_mock_e2e: 'verify-artifacts/pq3-contract-closure-20261230/pq3_cc_browser_report.json',
      started_at: startedAt,
      finished_at: new Date().toISOString(),
      harness_url: baseUrl,
      scenarios: [primary, filtered],
      assertion_sensitivity_checks: sensitivity,
      defect_discovered: false,
      pass: true,
    };

    const reportPath = path.join(outDir, 'b11_component_report.json');
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2) + '\n', 'utf8');
    console.log(JSON.stringify({
      pass: true,
      reportPath,
      scenarios: report.scenarios.map((s) => ({
        name: s.name,
        requests: s.relevantQueueRequests.map((r) => `offset=${r.offset}&limit=${r.limit}->${r.status}(${r.outcome})`),
        stepA_count: s.stepA.displayedCount,
        stepC_count: s.stepC.displayedCount,
        stepC_unchanged: s.stepC.identitiesUnchangedFromStepA,
        stepC_page: s.stepC.pageStatus,
        stepE_count: s.stepE.displayedCount,
        stepE_matches: s.stepE.matchesPage2Response,
        stepE_page: s.stepE.pageStatus,
      })),
      sensitivity_caught: `${sensitivity.filter((x) => x.caught).length}/${sensitivity.length}`,
    }, null, 2));
  } finally {
    await browser.close();
    await server.close();
  }
}

main().catch((err) => {
  console.error('B11 COMPONENT VERIFICATION FAILED:', err);
  process.exit(1);
});
