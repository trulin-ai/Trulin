import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  buildSourceReference,
  cleanCellToken,
  copyToClipboard,
  formatReadableClaim,
  humanizePredicate,
  parsePipeRow,
} from './claimDisplay.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

test('parsePipeRow parses pipe-delimited table rows into clean cells', () => {
  const cells = parsePipeRow('| (API Management) | (App Service Environment) | (SQL Managed Instance) |');
  assert.deepEqual(cells, ['API Management', 'App Service Environment', 'SQL Managed Instance']);
  assert.equal(parsePipeRow('Customer must pay within 30 days.'), null);
});

test('humanizePredicate converts machine snake_case predicates to readable labels', () => {
  assert.equal(humanizePredicate('has_aumanager_ase_linux'), 'Aumanager ase linux');
  assert.equal(humanizePredicate('requires_advance_notice'), 'Requires advance notice');
  assert.equal(humanizePredicate(''), 'Asserts');
});

test('cleanCellToken removes outer parentheses while preserving internal parens', () => {
  assert.equal(cleanCellToken('(API Management)'), 'API Management');
  assert.equal(cleanCellToken('Azure (Preview)'), 'Azure (Preview)');
  assert.equal(cleanCellToken(null), '');
});

test('formatReadableClaim produces readable sentences for table rows and preserves prose', () => {
  const tableSentence = formatReadableClaim({
    claimText: '| (API Management) | (App Service Environment) | (SQL Managed Instance) |',
    subject: '(API Management)',
    predicate: 'has_aumanager_ase_linux',
    object: '(App Service Environment)',
  });
  assert.equal(tableSentence, 'API Management — Aumanager ase linux: App Service Environment');

  const prose = formatReadableClaim({
    claimText: 'Customer must retain audit logs for 90 days.',
    subject: 'Customer',
    predicate: 'must_retain',
    object: 'audit logs for 90 days',
  });
  assert.equal(prose, 'Customer must retain audit logs for 90 days.');
});

test('copyToClipboard and buildSourceReference support Claim ID and evidence copy', async () => {
  let copied = '';
  const mockClipboard = {
    writeText: async (txt) => {
      copied = txt;
    },
  };
  const ref = buildSourceReference({
    documentTitle: 'Microsoft service documentation',
    page: 12,
    section: 'Hosting options',
    claimId: 'Claim_PABUAAGA_DBE1_76B34FF6',
  });
  assert.equal(
    ref,
    'Document: Microsoft service documentation | Page: 12 | Section: Hosting options | Claim ID: Claim_PABUAAGA_DBE1_76B34FF6'
  );
  const ok = await copyToClipboard('Claim_PABUAAGA_DBE1_76B34FF6', mockClipboard);
  assert.equal(ok, true);
  assert.equal(copied, 'Claim_PABUAAGA_DBE1_76B34FF6');
});

test('ClaimInspectorView exposes Readable view | Raw / Source toggle and copy actions', () => {
  const inspectorSrc = fs.readFileSync(
    path.resolve(__dirname, '../components/ClaimInspectorView.jsx'),
    'utf8'
  );
  assert.match(inspectorSrc, /Readable view/);
  assert.match(inspectorSrc, /Raw \/ Source/);
  assert.match(inspectorSrc, /Original extracted claim/);
  assert.match(inspectorSrc, /Evidence snippet/);
  assert.match(inspectorSrc, /Copy Claim ID/);
  assert.match(inspectorSrc, /Copy Evidence/);
});
