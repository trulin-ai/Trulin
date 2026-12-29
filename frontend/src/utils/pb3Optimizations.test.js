import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcDir = path.resolve(__dirname, '..');
const frontendDir = path.resolve(srcDir, '..');

test('PB3: all 11 secondary modals and drawers use ResilientModalBoundary with lazy loaders', () => {
  const app = fs.readFileSync(path.join(srcDir, 'App.jsx'), 'utf8');
  const lazyModals = [
    'SignInModal',
    'OrganizationSettingsModal',
    'OrganizationSetupWizardModal',
    'RbacMatrixModal',
    'ExecutiveRoiModal',
    'ComplianceDossierModal',
    'WebhookSettingsModal',
    'HitlEscalationModal',
    'RedTeamModal',
    'MerkleVerificationModal',
    'AssetInspectorDrawer',
  ];
  for (const name of lazyModals) {
    assert.match(app, new RegExp(`const load${name} = \\(\\) => import\\(`), `${name} must use dynamic import loader`);
    assert.match(app, new RegExp(`loader=\\{load${name}\\}`), `${name} must render via ResilientModalBoundary`);
    assert.doesNotMatch(app, new RegExp(`^import ${name} from`, 'm'), `${name} must not be statically imported`);
  }
  assert.match(app, /function prefetchTabChunk\(tabId\)/);
  assert.match(app, /onMouseEnter=\{\(\) => prefetchTabChunk\(item\.id\)\}/);
});

test('PB3: DocumentReader lazy-loads PDF and DOCX viewers instead of static bundle imports', () => {
  const reader = fs.readFileSync(path.join(srcDir, 'components', 'DocumentReader.jsx'), 'utf8');
  assert.doesNotMatch(reader, /^import PdfOverlayViewer/m);
  assert.doesNotMatch(reader, /^import DocxRawViewer/m);
  assert.match(reader, /const loadPdfViewer = \(\) => import\('\.\/document_viewers\/PdfOverlayViewer'\)/);
  assert.match(reader, /const loadDocxViewer = \(\) => import\('\.\/document_viewers\/DocxRawViewer'\)/);
  assert.match(reader, /const PdfOverlayViewer = lazy\(loadPdfViewer\)/);
  assert.match(reader, /const DocxRawViewer = lazy\(loadDocxViewer\)/);
});

test('PB3: ConnectorIcon removes confirmed 404 Iconify IDs and uses deterministic fallback state helper', () => {
  const icon = fs.readFileSync(path.join(srcDir, 'components', 'ConnectorIcon.jsx'), 'utf8');
  const deadIds = [
    'logos:confluent',
    'simple-icons:cyera',
    'logos:dagster',
    'simple-icons:dremio',
    'logos:dremio',
    'simple-icons:domo',
    'logos:domo',
    'simple-icons:fivetran',
    'logos:fivetran',
    'simple-icons:openlineage',
    'logos:openlineage',
    'logos:google-bigquery',
    'simple-icons:glean',
  ];
  for (const dead of deadIds) {
    assert.equal(icon.includes(`'${dead}'`), false, `Dead Iconify ID still present: ${dead}`);
  }
  assert.match(icon, /selectNextCandidateUrl/);
  assert.match(icon, /buildCandidateUrls/);
  assert.match(icon, /decoding="async"/);
  assert.doesNotMatch(icon, /FAILED_ICON_URLS/);
});

test('PB3: index.html drops unused Outfit Google Font', () => {
  const html = fs.readFileSync(path.join(frontendDir, 'index.html'), 'utf8');
  assert.equal(html.includes('Outfit'), false, 'Unused Outfit font should be removed');
});
