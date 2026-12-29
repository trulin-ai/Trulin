import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildCandidateUrls,
  createIconFailureCache,
  selectNextCandidateUrl,
} from './connectorIconState.js';

const toUrl = (icon) => `https://api.iconify.design/${icon.replace(':', '/')}.svg`;

test('preferred icon failure advances directly to vendor fallback without skipping', () => {
  const cache = createIconFailureCache();
  const candidates = buildCandidateUrls(['simple-icons:jira', 'logos:atlassian'], toUrl);
  const attempted = new Set();

  const first = selectNextCandidateUrl(candidates, attempted, cache);
  assert.equal(first, 'https://api.iconify.design/simple-icons/jira.svg');

  // Simulate onError: record failure AND mark attempted.
  cache.recordFailure(first);
  attempted.add(first);

  const second = selectNextCandidateUrl(candidates, attempted, cache);
  assert.equal(second, 'https://api.iconify.design/logos/atlassian.svg');
});

test('multiple consecutive failures advance in exact order and exhaust to null fallback', () => {
  const cache = createIconFailureCache();
  const candidates = buildCandidateUrls(
    ['simple-icons:foo', 'logos:foo', 'logos:bar'],
    toUrl
  );
  const attempted = new Set();
  const seen = [];

  while (true) {
    const next = selectNextCandidateUrl(candidates, attempted, cache);
    if (!next) break;
    seen.push(next);
    cache.recordFailure(next);
    attempted.add(next);
  }

  assert.deepEqual(seen, [
    'https://api.iconify.design/simple-icons/foo.svg',
    'https://api.iconify.design/logos/foo.svg',
    'https://api.iconify.design/logos/bar.svg',
  ]);
  assert.equal(selectNextCandidateUrl(candidates, attempted, cache), null);
});

test('previously cached failures are skipped immediately while preserving valid fallbacks', () => {
  const cache = createIconFailureCache();
  cache.recordFailure('https://api.iconify.design/simple-icons/jira.svg', { statusCode: 404 });

  const candidates = buildCandidateUrls(['simple-icons:jira', 'logos:atlassian'], toUrl);
  const selected = selectNextCandidateUrl(candidates, new Set(), cache);
  assert.equal(selected, 'https://api.iconify.design/logos/atlassian.svg');
});

test('switching connectors resets attempts so the new connector starts at its first valid icon', () => {
  const cache = createIconFailureCache();
  const jiraCandidates = buildCandidateUrls(['simple-icons:jira', 'logos:atlassian'], toUrl);
  const slackCandidates = buildCandidateUrls(['simple-icons:slack', 'logos:slack'], toUrl);

  // Exhaust jira in mount A
  const jiraAttempted = new Set(jiraCandidates);
  assert.equal(selectNextCandidateUrl(jiraCandidates, jiraAttempted, cache), null);

  // New connector B uses a fresh attempted set
  const slackAttempted = new Set();
  assert.equal(
    selectNextCandidateUrl(slackCandidates, slackAttempted, cache),
    'https://api.iconify.design/simple-icons/slack.svg'
  );
});

test('transient failure expires after TTL while permanent 404/410 stays suppressed', () => {
  let clock = 1_000;
  const cache = createIconFailureCache({ transientTtlMs: 5_000, now: () => clock });
  const transientUrl = 'https://api.iconify.design/simple-icons/slack.svg';
  const permanentUrl = 'https://api.iconify.design/simple-icons/dead.svg';

  cache.recordFailure(transientUrl); // unclassified img onError -> transient
  cache.recordFailure(permanentUrl, { statusCode: 404 });

  assert.equal(cache.isSuppressed(transientUrl), true);
  assert.equal(cache.isSuppressed(permanentUrl), true);

  // Before TTL expires
  clock = 5_999;
  assert.equal(cache.isSuppressed(transientUrl), true);
  assert.equal(cache.isSuppressed(permanentUrl), true);

  // After TTL expires: transient recovers, permanent remains suppressed
  clock = 6_000;
  assert.equal(cache.isSuppressed(transientUrl), false);
  assert.equal(cache.isSuppressed(permanentUrl), true);

  // Subsequent success clears transient entry explicitly
  cache.recordFailure(transientUrl);
  assert.equal(cache.isSuppressed(transientUrl), true);
  cache.recordSuccess(transientUrl);
  assert.equal(cache.isSuppressed(transientUrl), false);
});

test('duplicate preferred and fallback entries are deduplicated to avoid duplicate requests', () => {
  const candidates = buildCandidateUrls(
    ['logos:google-cloud', 'logos:google-cloud', null, undefined],
    toUrl
  );
  assert.deepEqual(candidates, ['https://api.iconify.design/logos/google-cloud.svg']);
});
