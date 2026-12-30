import React, { useEffect, useRef, useState } from 'react';
import { renderAsync } from 'docx-preview';

const A4_PAGE_WIDTH = 794;
const A4_PAGE_HEIGHT = 1123;
const PAGE_PAD_Y = 56;
const PAGE_PAD_X = 64;
const MAX_BODY_HEIGHT = A4_PAGE_HEIGHT - PAGE_PAD_Y * 2;

const DANGEROUS_ELEMENTS = new Set([
  'iframe', 'frame', 'frameset', 'script', 'noscript', 'object', 'embed',
  'applet', 'form', 'input', 'button', 'textarea', 'select', 'meta',
  'link', 'base', 'audio', 'video', 'source', 'track', 'portal',
]);

const SAFE_LINK_SCHEME_RE = /^(?:https?:|mailto:|#)/i;
const SAFE_INLINE_IMAGE_RE = /^(?:data:image\/(?:png|jpeg|jpg|gif|webp|bmp);base64,[A-Za-z0-9+/=\s]+|blob:|#)/i;
const UNSAFE_CSS_VALUE_RE = /expression\s*\(|javascript\s*:|vbscript\s*:|data\s*:\s*text\/html|url\s*\(\s*['"]?\s*(?:https?:|\/\/|file:|javascript:|vbscript:|data\s*:\s*image\/svg\+xml)/gi;

function _sanitizeCssText(cssText) {
  if (!cssText) return '';
  return cssText
    .replace(/@import\b[^;]*;?/gi, '')
    .replace(/url\s*\(\s*['"]?\s*(?:https?:|\/\/|file:|javascript:|vbscript:|data\s*:\s*image\/svg\+xml|data\s*:\s*text\/html)[^)]*\)/gi, 'none')
    .replace(/expression\s*\([^)]*\)/gi, 'none')
    .replace(/javascript\s*:/gi, '')
    .replace(/vbscript\s*:/gi, '');
}

/**
 * Defense-in-depth DOM sanitizer for docx-preview output.
 * Strips active elements, event handlers, embedded frames, scripts, and external resource fetches.
 */
export function sanitizeDocxContainer(rootEl) {
  if (!rootEl || typeof rootEl.querySelectorAll !== 'function') return;

  // 1. Remove active/dangerous elements outright.
  const allEls = Array.from(rootEl.querySelectorAll('*'));
  for (const el of allEls) {
    if (!el.parentNode) continue;
    const tag = (el.tagName || '').toLowerCase();
    if (DANGEROUS_ELEMENTS.has(tag)) {
      el.remove();
      continue;
    }

    // 2. Sanitize embedded <style> blocks against @import, expression(), and external url() fetches.
    if (tag === 'style') {
      const cleaned = _sanitizeCssText(el.textContent || '');
      if (cleaned !== (el.textContent || '')) {
        el.textContent = cleaned;
      }
      continue;
    }

    // 3. Inspect and sanitize attributes.
    const attrs = Array.from(el.attributes || []);
    for (const attr of attrs) {
      const name = attr.name.toLowerCase();
      const val = (attr.value || '').trim();

      if (name.startsWith('on') || name === 'srcdoc' || name === 'formaction' || name === 'xlink:actuate') {
        el.removeAttribute(attr.name);
        continue;
      }

      if (name === 'style') {
        UNSAFE_CSS_VALUE_RE.lastIndex = 0;
        if (UNSAFE_CSS_VALUE_RE.test(val) || /@import\b/i.test(val)) {
          el.setAttribute(attr.name, _sanitizeCssText(val));
        }
        continue;
      }

      if (name === 'href' || name === 'xlink:href') {
        if (tag === 'a') {
          if (!SAFE_LINK_SCHEME_RE.test(val)) {
            el.removeAttribute(attr.name);
          } else {
            el.setAttribute('rel', 'noopener noreferrer');
            el.setAttribute('target', '_blank');
          }
        } else if (!SAFE_INLINE_IMAGE_RE.test(val)) {
          el.removeAttribute(attr.name);
        }
        continue;
      }

      if (name === 'src' || name === 'poster' || name === 'background' || name === 'action') {
        if ((tag === 'img' || tag === 'image') && name === 'src' && SAFE_INLINE_IMAGE_RE.test(val)) {
          continue;
        }
        el.removeAttribute(attr.name);
      }
    }
  }
}

export function DocxThumbnail({ pageEl, width = 84 }) {
  const hostRef = useRef(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host || !pageEl) return;
    host.innerHTML = '';
    const clone = pageEl.cloneNode(true);
    sanitizeDocxContainer(clone);
    clone.setAttribute('data-docx-thumbnail', 'true');
    clone.removeAttribute('data-docx-main-page');
    const scale = width / A4_PAGE_WIDTH;
    clone.style.margin = '0';
    clone.style.boxShadow = 'none';
    clone.style.pointerEvents = 'none';
    clone.style.transform = `scale(${scale})`;
    clone.style.transformOrigin = 'top left';
    clone.style.width = `${A4_PAGE_WIDTH}px`;
    clone.style.minHeight = `${A4_PAGE_HEIGHT}px`;
    clone.style.height = `${A4_PAGE_HEIGHT}px`;
    clone.style.overflow = 'hidden';
    host.appendChild(clone);
    return () => {
      if (host) host.innerHTML = '';
    };
  }, [pageEl, width]);

  return (
    <div
      ref={hostRef}
      style={{
        width: `${width}px`,
        height: `${Math.round(width * (A4_PAGE_HEIGHT / A4_PAGE_WIDTH))}px`,
        overflow: 'hidden',
        position: 'relative',
        background: '#FFFFFF',
      }}
    />
  );
}

function _collectFlowBlocks(rootEl) {
  const blocks = [];
  const walk = (parent) => {
    for (const node of Array.from(parent.children)) {
      const tag = node.tagName ? node.tagName.toLowerCase() : '';
      if (tag === 'article' || tag === 'section') {
        walk(node);
      } else if (tag === 'div' && node.children.length > 1 && node.getBoundingClientRect().height > MAX_BODY_HEIGHT * 0.75) {
        walk(node);
      } else {
        blocks.push(node);
      }
    }
  };
  walk(rootEl);
  return blocks;
}

function paginateDocxSections(wrapper) {
  const sections = Array.from(wrapper.querySelectorAll('section.trulin-docx-page'));
  if (sections.length === 0) return [];

  const finalPages = [];
  const createPageSection = (template) => {
    const sec = document.createElement('section');
    sec.className = template.className || 'trulin-docx-page';
    sec.setAttribute('data-docx-main-page', 'true');
    sec.style.width = `${A4_PAGE_WIDTH}px`;
    sec.style.minHeight = `${A4_PAGE_HEIGHT}px`;
    sec.style.height = `${A4_PAGE_HEIGHT}px`;
    sec.style.padding = `${PAGE_PAD_Y}px ${PAGE_PAD_X}px`;
    sec.style.boxSizing = 'border-box';
    sec.style.background = '#FFFFFF';
    sec.style.boxShadow = '0 2px 10px rgba(15, 23, 42, 0.12)';
    sec.style.margin = '0';
    sec.style.overflow = 'hidden';
    return sec;
  };

  for (const sec of sections) {
    sec.style.width = `${A4_PAGE_WIDTH}px`;
    sec.style.padding = `${PAGE_PAD_Y}px ${PAGE_PAD_X}px`;
    sec.style.boxSizing = 'border-box';

    const blocks = _collectFlowBlocks(sec);
    if (blocks.length === 0) {
      finalPages.push(createPageSection(sec));
      continue;
    }

    // Measure heights before moving DOM nodes
    const measured = blocks.map((node) => {
      const rect = node.getBoundingClientRect();
      const cs = window.getComputedStyle(node);
      const mt = parseFloat(cs.marginTop || '0') || 0;
      const mb = parseFloat(cs.marginBottom || '0') || 0;
      return { node, height: Math.max(12, rect.height + mt + mb) };
    });

    let currentPage = createPageSection(sec);
    let currentHeight = 0;

    for (const { node, height: childH } of measured) {
      if (currentPage.children.length > 0 && currentHeight + childH > MAX_BODY_HEIGHT) {
        finalPages.push(currentPage);
        currentPage = createPageSection(sec);
        currentHeight = 0;
      }
      currentPage.appendChild(node);
      currentHeight += childH;
    }

    if (currentPage.children.length > 0) {
      finalPages.push(currentPage);
    }
  }

  // Replace wrapper contents with cleanly paginated A4 pages
  const targetHost = sections[0].parentElement || wrapper;
  sections.forEach((s) => s.remove());
  targetHost.style.display = 'flex';
  targetHost.style.flexDirection = 'column';
  targetHost.style.alignItems = 'center';
  targetHost.style.gap = '14px';
  targetHost.style.background = 'transparent';
  targetHost.style.padding = '0';

  for (const pg of finalPages) {
    targetHost.appendChild(pg);
  }
  return finalPages;
}

export default function DocxRawViewer({
  docxData,
  zoomPct = 100,
  onPagesLoaded = null,
  onActivePageChange = null,
  pageRefs = null,
}) {
  const containerRef = useRef(null);
  const scrollRef = useRef(null);
  const localPageRefs = useRef([]);
  const effectivePageRefs = pageRefs || localPageRefs;
  const [pageCount, setPageCount] = useState(0);
  const [error, setError] = useState('');
  const [rendering, setRendering] = useState(true);
  const scale = zoomPct / 100;

  useEffect(() => {
    if (!docxData || !containerRef.current) return;
    let cancelled = false;
    setRendering(true);
    setError('');
    containerRef.current.innerHTML = '';

    renderAsync(docxData.slice().buffer, containerRef.current, undefined, {
      className: 'trulin-docx-page',
      inWrapper: true,
      ignoreWidth: true,
      ignoreHeight: true,
      ignoreFonts: false,
      breakPages: true,
      useBase64URL: true,
      renderAltChunks: false,
    })
      .then(() => {
        if (cancelled || !containerRef.current) return;
        sanitizeDocxContainer(containerRef.current);
        const pageEls = paginateDocxSections(containerRef.current);
        effectivePageRefs.current = pageEls;
        setPageCount(pageEls.length);
        onPagesLoaded?.(pageEls);
        setRendering(false);
      })
      .catch((err) => {
        if (!cancelled) {
          console.error('DocxRawViewer error:', err);
          setError(err?.message || 'Unable to preview Word document');
          setPageCount(0);
          onPagesLoaded?.([]);
          setRendering(false);
        }
      });

    return () => {
      cancelled = true;
      setPageCount(0);
      onPagesLoaded?.([]);
    };
  }, [docxData]);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el || pageCount === 0 || !onActivePageChange) return;
    let lastPage = -1;
    const onScroll = () => {
      const containerRect = el.getBoundingClientRect();
      const thresholdY = containerRect.top + el.clientHeight * 0.35;
      let found = 1;
      for (let i = 0; i < pageCount; i++) {
        const node = effectivePageRefs.current[i];
        if (!node) continue;
        if (node.getBoundingClientRect().top <= thresholdY) {
          found = i + 1;
        }
      }
      if (found !== lastPage) {
        lastPage = found;
        onActivePageChange(found);
      }
    };
    el.addEventListener('scroll', onScroll, { passive: true });
    return () => el.removeEventListener('scroll', onScroll);
  }, [pageCount, onActivePageChange, effectivePageRefs]);

  return (
    <div
      ref={scrollRef}
      data-docx-viewer-role="main"
      data-docx-page-count={pageCount}
      style={{
        flex: 1,
        minHeight: 0,
        width: '100%',
        overflow: 'auto',
        background: '#F7F5F0',
        padding: '18px',
        boxSizing: 'border-box',
      }}
    >
      {rendering && (
        <div style={{ textAlign: 'center', color: '#64748B', fontSize: '0.84rem', padding: '24px' }}>
          Rendering Word document pages...
        </div>
      )}
      {error && (
        <div style={{ textAlign: 'center', color: '#B91C1C', fontSize: '0.82rem', padding: '24px' }}>
          {error}
        </div>
      )}
      <div
        ref={containerRef}
        style={{
          transform: scale !== 1 ? `scale(${scale})` : 'none',
          transformOrigin: 'top center',
        }}
      />
    </div>
  );
}
