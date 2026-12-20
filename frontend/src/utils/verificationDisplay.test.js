import test from 'node:test';
import assert from 'node:assert/strict';
import { resolveVerificationDisplay } from './verificationDisplay.js';

test('missing historical metadata never renders verified badge or 1.0 score', () => {
  const res = resolveVerificationDisplay({ structured: null, meta: {} });
  assert.equal(res.isVerified, false);
  assert.equal(res.mcpEligible, false);
  assert.equal(res.groundingScore, null);
  assert.equal(res.statusKey, 'HISTORICAL_UNAVAILABLE');
  assert.doesNotMatch(res.badgeText, /SUPPORTED BY VERIFIED RULES/i);
});

test('null grounding score stays null', () => {
  const res = resolveVerificationDisplay({
    structured: { grounding_score: null, status: 'SUPPORTED' },
    meta: { answer_verified: false },
  });
  assert.equal(res.groundingScore, null);
  assert.equal(res.isVerified, false);
  assert.equal(res.mcpEligible, false);
});

test('partially grounded never renders verified or mcpEligible', () => {
  const res = resolveVerificationDisplay({
    structured: { status: 'PARTIAL', verification_status: 'PARTIALLY_GROUNDED', grounding_score: 0.8 },
    meta: { answer_verified: true, mcp_eligible: true },
  });
  assert.equal(res.isVerified, false);
  assert.equal(res.mcpEligible, false);
  assert.equal(res.statusKey, 'PARTIALLY_GROUNDED');
});

test('explicit abstention stays unverified and mcp ineligible', () => {
  const res = resolveVerificationDisplay({
    structured: { status: 'ABSTAINED', verification_status: 'NO_VERIFIED_RULE', grounding_score: 0.0 },
    meta: { is_abstention: true, answer_verified: false, mcp_eligible: false },
  });
  assert.equal(res.isVerified, false);
  assert.equal(res.mcpEligible, false);
  assert.equal(res.statusKey, 'ABSTAINED');
});

test('contradictory verification metadata fails closed', () => {
  const res = resolveVerificationDisplay({
    structured: { status: 'SUPPORTED', verification_status: 'VERIFIED', grounding_score: 1.0 },
    meta: { answer_verified: false, mcp_eligible: false },
  });
  assert.equal(res.isVerified, false);
  assert.equal(res.mcpEligible, false);
  assert.equal(res.statusKey, 'UNVERIFIED');
});

test('fully server-verified response renders green verified badge', () => {
  const res = resolveVerificationDisplay({
    structured: { status: 'SUPPORTED', verification_status: 'VERIFIED', grounding_score: 0.95 },
    meta: { answer_verified: true, mcp_eligible: true, answer_status: 'VERIFIED' },
  });
  assert.equal(res.isVerified, true);
  assert.equal(res.mcpEligible, true);
  assert.equal(res.groundingScore, 0.95);
  assert.match(res.badgeText, /SUPPORTED BY VERIFIED RULES/);
});
