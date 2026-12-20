import test from 'node:test';
import assert from 'node:assert/strict';
import { resolveConflictPathways } from './conflictPathways.js';

test('retrieval conflict schema renders both source names and operative claim texts', () => {
  const pathways = resolveConflictPathways(null, [{
    source_a: 'Enterprise Data Retention Standard',
    source_b: 'Cloud Archive Addendum',
    claim_a_id: 'claim-a',
    claim_b_id: 'claim-b',
    claim_a_text: 'Customer Data is retained for 30 days after account cancellation before permanent deletion.',
    claim_b_text: 'Customer Data is retained for 90 days after account cancellation before permanent deletion.',
  }]);

  assert.equal(pathways.length, 2);
  assert.equal(pathways[0].source_title, 'Enterprise Data Retention Standard');
  assert.equal(pathways[0].claim_id, 'claim-a');
  assert.match(pathways[0].rule_summary, /30 days/);
  assert.equal(pathways[1].source_title, 'Cloud Archive Addendum');
  assert.equal(pathways[1].claim_id, 'claim-b');
  assert.match(pathways[1].rule_summary, /90 days/);
});

test('structured pathways remain available when retrieval conflict detail is absent', () => {
  const structuredPathway = {
    path_label: 'Path A: Existing policy',
    source_title: 'Existing policy',
    rule_summary: 'The rule is retained for 30 days.',
  };
  const pathways = resolveConflictPathways({ pathways: [structuredPathway] }, []);

  assert.deepEqual(pathways, [structuredPathway]);
});

test('incomplete conflict records do not fabricate source or rule placeholders', () => {
  const pathways = resolveConflictPathways(null, [{ conflict_type: 'incompatible_numeric_value' }]);
  assert.deepEqual(pathways, []);
});
