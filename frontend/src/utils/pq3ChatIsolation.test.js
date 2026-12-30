import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { resolveVerificationDisplay } from './verificationDisplay.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const chatPath = path.resolve(__dirname, '../components/AgentChatPlayground.jsx');

test('PQ3-D11: AgentChatPlayground enforces AbortController, scope generation guards, and synchronous clear', () => {
  const src = fs.readFileSync(chatPath, 'utf8');
  assert.match(src, /const sessionReqRef = useRef\(0\);/);
  assert.match(src, /const detailReqRef = useRef\(0\);/);
  assert.match(src, /const streamAbortRef = useRef\(null\);/);
  assert.match(src, /new AbortController\(\)/);
  assert.match(src, /activeScopeKeyRef\.current !== reqScope/);
  assert.match(src, /activeScopeKeyRef\.current !== sendScopeKey \|\| detailReqRef\.current !== sendDetailGen/);
  assert.match(src, /setMessages\(\[\]\);/);
});

test('PQ3-D15: resolveVerificationDisplay fails closed on abstained, disputed, partial, unverified, and provider-error states', () => {
  const verified = resolveVerificationDisplay({
    structured: { status: 'SUPPORTED', verification_status: 'VERIFIED', grounding_score: 0.92 },
    meta: { answer_verified: true, mcp_eligible: true, answer_status: 'VERIFIED' },
  });
  assert.equal(verified.statusKey, 'VERIFIED');
  assert.equal(verified.isVerified, true);

  for (const [label, meta] of [
    ['abstained', { is_abstention: true, answer_status: 'NO_VERIFIED_RULE', answer_verified: false }],
    ['disputed', { answer_status: 'DISPUTED', answer_verified: false }],
    ['partial', { answer_status: 'PARTIALLY_GROUNDED', answer_verified: false }],
    ['citation_mismatch', { answer_status: 'CITATION_MISMATCH', answer_verified: false }],
    ['provider_error', { answer_status: 'UNVERIFIED', contract_status: 'ABSTAINED', is_abstention: true, answer_verified: false }],
    ['historical_empty', {}],
  ]) {
    const out = resolveVerificationDisplay({ meta });
    assert.equal(out.isVerified, false, `${label} must never render verified`);
    assert.equal(out.mcpEligible, false, `${label} must never be MCP eligible`);
  }
});
