import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const componentsDir = path.resolve(__dirname, '../components');

function readComp(name) {
  return fs.readFileSync(path.join(componentsDir, name), 'utf8');
}

describe('PQ1 product honesty and mobile sign-in regressions', () => {
  it('AuthLandingView stacks responsively on mobile so sign-in stays in viewport', () => {
    const src = readComp('AuthLandingView.jsx');
    assert.match(src, /@media \(max-width: 768px\)/);
    assert.match(src, /grid-template-columns:\s*1fr\s*!important/);
    assert.match(src, /trulin-auth-panel[\s\S]*order:\s*1/);
    assert.match(src, /overflowY:\s*'auto'/);
  });

  it('SmartDocumentCanvas never falls back to fabricated AeroVelo OP-204 SOP text', () => {
    const src = readComp('SmartDocumentCanvas.jsx');
    assert.doesNotMatch(src, /AeroVelo Logistics Global/);
    assert.doesNotMatch(src, /Valve-B units/);
    assert.match(src, /Document content is unavailable for preview/);
  });

  it('VisualLineageGraph removes fabricated hash, trust score, and draft banner metrics', () => {
    const src = readComp('VisualLineageGraph.jsx');
    assert.doesNotMatch(src, /e8f7a912b404d09c31405eb62a71f008432a/);
    assert.doesNotMatch(src, /Simulated Trust:.*98%/);
    assert.doesNotMatch(src, /AI Grounding:.*100% Safe/);
    assert.match(src, /doc\?\.content_uri \|\| currentVer\?\.content_uri/);
    assert.match(src, /No scores yet/);
  });

  it('HomeOverview does not fabricate 100% Decision Safety or static upward sparklines', () => {
    const src = readComp('HomeOverview.jsx');
    assert.doesNotMatch(src, /allowRatePct \?\? citationAccuracyPct \?\? 100/);
    assert.match(src, /totalDecisions > 0 && stats\.auditSummary\?\.allow_rate_pct != null/);
    assert.match(src, /totalDecisions > 0 && stats\.auditSummary\?\.avg_latency_ms != null/);
    assert.match(src, /allowRatePct \?\? citationAccuracyPct \?\? null/);
    assert.match(src, /No audited decisions yet/);
    assert.doesNotMatch(src, /<MiniSparkline/);
  });

  it('WebhookSettingsModal does not display hardcoded < 50ms Async SLA claim', () => {
    const src = readComp('WebhookSettingsModal.jsx');
    assert.doesNotMatch(src, /&lt;\s*50ms Async|< 50ms Async/);
    assert.match(src, /Async Queue/);
  });
});
