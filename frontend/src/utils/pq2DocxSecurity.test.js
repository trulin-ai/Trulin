import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const viewerPath = path.resolve(__dirname, '../components/document_viewers/DocxRawViewer.jsx');

test('DocxRawViewer disables renderAltChunks and sanitizes before pagination', () => {
  const src = fs.readFileSync(viewerPath, 'utf8');
  assert.match(src, /renderAltChunks\s*:\s*false/);
  const sanitizeIdx = src.indexOf('sanitizeDocxContainer(containerRef.current)');
  const paginateIdx = src.indexOf('paginateDocxSections(containerRef.current)');
  assert.ok(sanitizeIdx > -1, 'Expected sanitizeDocxContainer(containerRef.current)');
  assert.ok(paginateIdx > sanitizeIdx, 'Expected sanitization before pagination');
  assert.match(src, /setAttribute\('data-docx-thumbnail',\s*'true'\)/);
  assert.match(src, /setAttribute\('data-docx-main-page',\s*'true'\)/);
});
