import test from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizeDecisionVerdict,
  isLegacyReviewVerdict,
  isReviewRequiredVerdict,
  getDecisionDisplay,
} from './decisionDisplay.js';

test('canonical governance verdicts remain distinct', () => {
  assert.equal(normalizeDecisionVerdict('ALLOW'), 'ALLOW');
  assert.equal(normalizeDecisionVerdict('REQUIRE_REVIEW'), 'REQUIRE_REVIEW');
  assert.equal(normalizeDecisionVerdict('BLOCK'), 'BLOCK');
  assert.equal(normalizeDecisionVerdict('CLARIFY'), 'CLARIFY');
});

test('legacy REVIEW maps to REQUIRE_REVIEW and remains non-authorizing', () => {
  assert.equal(normalizeDecisionVerdict('REVIEW'), 'REQUIRE_REVIEW');
  assert.equal(normalizeDecisionVerdict(' review '), 'REQUIRE_REVIEW');
  assert.equal(isLegacyReviewVerdict('REVIEW'), true);
  assert.equal(isLegacyReviewVerdict('REQUIRE_REVIEW'), false);
  assert.equal(isReviewRequiredVerdict('REVIEW'), true);
  assert.equal(isReviewRequiredVerdict('REQUIRE_REVIEW'), true);
  const disp = getDecisionDisplay('REVIEW');
  assert.equal(disp.canonical, 'REQUIRE_REVIEW');
  assert.equal(disp.isAuthorizing, false);
  assert.equal(disp.isLegacyReview, true);
  assert.match(disp.label, /REQUIRE_REVIEW/);
});

test('unknown or missing verdicts fail closed and never normalize to ALLOW', () => {
  for (const bad of ['', '   ', null, undefined, 'PERMIT_ALL', 'UNKNOWN_ENUM']) {
    assert.equal(normalizeDecisionVerdict(bad), null);
    const disp = getDecisionDisplay(bad);
    assert.equal(disp.canonical, 'UNKNOWN');
    assert.equal(disp.isAuthorizing, false);
  }
});
