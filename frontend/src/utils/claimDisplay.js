/**
 * Helpers for presenting extracted claims, table-row evidence, and machine predicates
 * in a clean, human-readable format without altering underlying stored data.
 */

export function cleanCellToken(value) {
  if (value == null) return '';
  let s = String(value).trim();
  if (s.startsWith('(') && s.endsWith(')') && s.length > 2) {
    const inner = s.slice(1, -1).trim();
    if (!inner.includes('(') && !inner.includes(')')) {
      s = inner;
    }
  }
  return s;
}

export function humanizePredicate(predicate) {
  if (!predicate) return 'Asserts';
  let raw = String(predicate).trim();
  if (!raw) return 'Asserts';
  raw = raw.replace(/^(has|is)_+/i, '');
  const spaced = raw.replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
  if (!spaced) return String(predicate);
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function parsePipeRow(rawText) {
  if (!rawText) return null;
  const text = String(rawText).trim();
  if (!text.includes('|')) return null;
  const pipeCount = (text.match(/\|/g) || []).length;
  if (pipeCount < 2) return null;
  const cells = text
    .split('|')
    .map((c) => cleanCellToken(c))
    .filter((c) => c.length > 0 && !/^[-:]+$/.test(c));
  return cells.length >= 2 ? cells : null;
}

export function formatReadableClaim({ claimText, subject, predicate, object }) {
  const cleanSubj = cleanCellToken(subject);
  const cleanObj = cleanCellToken(object);
  const humanPred = humanizePredicate(predicate);
  const raw = claimText ? String(claimText).trim() : '';
  const cells = parsePipeRow(raw);

  if (!cells && raw) {
    return raw;
  }
  if (cleanSubj && cleanObj) {
    return `${cleanSubj} — ${humanPred}: ${cleanObj}`;
  }
  if (cells) {
    return cells.join(' • ');
  }
  return raw || 'Extracted claim';
}

export function buildSourceReference({ documentTitle, page, section, claimId }) {
  const parts = [];
  if (documentTitle) parts.push(`Document: ${documentTitle}`);
  if (page != null && page !== '') parts.push(`Page: ${page}`);
  if (section) parts.push(`Section: ${section}`);
  if (claimId) parts.push(`Claim ID: ${claimId}`);
  return parts.join(' | ');
}

export async function copyToClipboard(text, clipboardImpl = null) {
  const value = text == null ? '' : String(text);
  if (!value) return false;
  const navClipboard = clipboardImpl || (typeof navigator !== 'undefined' ? navigator.clipboard : null);
  if (navClipboard && typeof navClipboard.writeText === 'function') {
    await navClipboard.writeText(value);
    return true;
  }
  return false;
}
