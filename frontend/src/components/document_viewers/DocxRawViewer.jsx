import React, { useEffect, useRef, useState } from 'react';
import { renderAsync } from 'docx-preview';

const A4_PAGE_WIDTH = 794;
const A4_PAGE_HEIGHT = 1123;
const PAGE_PAD_Y = 56;
const PAGE_PAD_X = 64;
const MAX_BODY_HEIGHT = A4_PAGE_HEIGHT - PAGE_PAD_Y * 2;

export function DocxThumbnail({ pageEl, width = 84 }) {
  const hostRef = useRef(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host || !pageEl) return;
    host.innerHTML = '';
    const clone = pageEl.cloneNode(true);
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

function paginateDocxSections(wrapper) {
  const sections = Array.from(wrapper.querySelectorAll('section.trulin-docx-page'));
  if (sections.length === 0) return [];

  const finalPages = [];
  const createPageSection = (template) => {
    const sec = document.createElement('section');
    sec.className = template.className || 'trulin-docx-page';
    sec.style.width = `${A4_PAGE_WIDTH}px`;
    sec.style.minHeight = `${A4_PAGE_HEIGHT}px`;
    sec.style.padding = `${PAGE_PAD_Y}px ${PAGE_PAD_X}px`;
    sec.style.boxSizing = 'border-box';
    sec.style.background = '#FFFFFF';
    sec.style.boxShadow = '0 2px 10px rgba(15, 23, 42, 0.12)';
    sec.style.margin = '0';
    sec.style.overflow = 'hidden';
    return sec;
  };

  for (const sec of sections) {
    // Normalize section sizing before measuring children
    sec.style.width = `${A4_PAGE_WIDTH}px`;
    sec.style.padding = `${PAGE_PAD_Y}px ${PAGE_PAD_X}px`;
    sec.style.boxSizing = 'border-box';

    const children = Array.from(sec.children);
    if (children.length === 0) {
      const emptyPage = createPageSection(sec);
      finalPages.push(emptyPage);
      continue;
    }

    let currentPage = createPageSection(sec);
    let currentHeight = 0;

    for (const child of children) {
      const rect = child.getBoundingClientRect();
      const cs = window.getComputedStyle(child);
      const mt = parseFloat(cs.marginTop || '0') || 0;
      const mb = parseFloat(cs.marginBottom || '0') || 0;
      const childH = Math.max(12, rect.height + mt + mb);

      if (currentPage.children.length > 0 && currentHeight + childH > MAX_BODY_HEIGHT) {
        finalPages.push(currentPage);
        currentPage = createPageSection(sec);
        currentHeight = 0;
      }
      currentPage.appendChild(child);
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
  pageRefs = null,
}) {
  const containerRef = useRef(null);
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
    })
      .then(() => {
        if (cancelled || !containerRef.current) return;
        const pageEls = paginateDocxSections(containerRef.current);
        if (pageRefs?.current) {
          pageRefs.current = pageEls;
        }
        onPagesLoaded?.(pageEls);
        setRendering(false);
      })
      .catch((err) => {
        if (!cancelled) {
          console.error('DocxRawViewer error:', err);
          setError(err?.message || 'Unable to preview Word document');
          onPagesLoaded?.([]);
          setRendering(false);
        }
      });

    return () => {
      cancelled = true;
      onPagesLoaded?.([]);
    };
  }, [docxData]);

  return (
    <div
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
