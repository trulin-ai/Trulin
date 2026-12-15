import React, { useEffect, useMemo, useRef, useState } from 'react';
import * as pdfjsLib from 'pdfjs-dist';
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

const BLOCK_STYLES = {
  heading: { border: '#EA580C', bg: 'rgba(234, 88, 12, 0.12)', label: 'Heading' },
  table: { border: '#2563EB', bg: 'rgba(37, 99, 235, 0.12)', label: 'Table' },
  claim: { border: '#D97706', bg: 'rgba(245, 158, 11, 0.22)', label: 'Claim' },
  paragraph: { border: '#10B981', bg: 'rgba(16, 185, 129, 0.06)', label: 'Paragraph' },
};

function normalizeMatchText(s) {
  return (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
}

function PdfCanvasPage({ pageProxy, scale, canonicalPage, claims, showOverlay, selectedBlockId, onSelectBlock }) {
  const canvasRef = useRef(null);
  const [dims, setDims] = useState({ width: 595 * scale, height: 842 * scale });
  const [derivedBoxes, setDerivedBoxes] = useState([]);

  useEffect(() => {
    let cancelled = false;
    const viewport = pageProxy.getViewport({ scale });
    setDims({ width: viewport.width, height: viewport.height });
    const canvas = canvasRef.current;
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(viewport.width * dpr);
    canvas.height = Math.floor(viewport.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const task = pageProxy.render({ canvasContext: ctx, viewport });
    task.promise.catch(() => {});
    return () => {
      cancelled = true;
      try { task.cancel(); } catch {}
    };
  }, [pageProxy, scale]);

  const blocks = canonicalPage?.blocks || [];
  const hasNativeBboxes = useMemo(() => blocks.some((b) => Boolean(b.bbox)), [blocks]);

  // Fallback: when backend parser didn't emit bbox coordinates (e.g. pypdf), derive viewport boxes via pdf.js textContent
  useEffect(() => {
    let cancelled = false;
    if (!showOverlay || hasNativeBboxes) {
      setDerivedBoxes([]);
      return;
    }

    const viewport = pageProxy.getViewport({ scale });
    const headingTexts = blocks
      .filter((b) => b.block_type === 'heading' && (b.text || '').trim().length >= 3)
      .map((b) => ({ id: b.id, norm: normalizeMatchText(b.text), raw: b.text }));
    const tableTexts = blocks
      .filter((b) => b.block_type === 'table')
      .flatMap((b) => {
        const hdrs = b.table_data?.headers || [];
        const firstRow = b.table_data?.rows?.[0] || [];
        return [...hdrs, ...firstRow]
          .filter((c) => (c || '').trim().length >= 4)
          .map((c) => ({ id: b.id, norm: normalizeMatchText(c), raw: c }));
      });
    const claimSnippets = (Array.isArray(claims) ? claims : [])
      .map((c, idx) => {
        const span = c.evidence?.[0]?.text_span || c.statement || '';
        return { id: c.id || `claim_${idx}`, norm: normalizeMatchText(span).slice(0, 64), raw: span };
      })
      .filter((c) => c.norm.length >= 10);

    pageProxy
      .getTextContent()
      .then((tc) => {
        if (cancelled) return;
        const boxes = [];
        for (const item of tc.items || []) {
          const itemStr = normalizeMatchText(item.str);
          if (itemStr.length < 3) continue;

          let kind = null;
          let targetId = null;
          let title = '';

          const hMatch = headingTexts.find((h) => h.norm === itemStr || (itemStr.length >= 6 && h.norm.includes(itemStr)));
          if (hMatch) {
            kind = 'heading';
            targetId = hMatch.id;
            title = `Heading: ${hMatch.raw}`;
          } else {
            const cMatch = claimSnippets.find((c) => itemStr.length >= 10 && c.norm.includes(itemStr));
            if (cMatch) {
              kind = 'claim';
              targetId = cMatch.id;
              title = `Claim: ${cMatch.raw.slice(0, 80)}`;
            } else {
              const tMatch = tableTexts.find((t) => itemStr.length >= 4 && t.norm.includes(itemStr));
              if (tMatch) {
                kind = 'table';
                targetId = tMatch.id;
                title = `Table cell: ${tMatch.raw}`;
              }
            }
          }

          if (!kind) continue;

          const tx = pdfjsLib.Util.transform(viewport.transform, item.transform);
          const fontH = Math.max(10, Math.hypot(tx[2], tx[3]) || (item.height || 10) * scale);
          const w = Math.max(8, (item.width || 24) * scale);
          const left = tx[4];
          const top = tx[5] - fontH * 0.85;

          boxes.push({
            id: targetId,
            kind,
            title,
            left,
            top,
            width: w,
            height: fontH * 1.15,
          });
        }
        setDerivedBoxes(boxes);
      })
      .catch(() => {
        if (!cancelled) setDerivedBoxes([]);
      });

    return () => {
      cancelled = true;
    };
  }, [showOverlay, hasNativeBboxes, pageProxy, scale, blocks, claims]);

  return (
    <div
      style={{
        position: 'relative',
        width: `${Math.round(dims.width)}px`,
        height: `${Math.round(dims.height)}px`,
        background: '#FFFFFF',
        boxShadow: '0 2px 10px rgba(15, 23, 42, 0.12)',
        flexShrink: 0,
      }}
    >
      <canvas
        ref={canvasRef}
        style={{ width: `${Math.round(dims.width)}px`, height: `${Math.round(dims.height)}px`, display: 'block' }}
      />

      {showOverlay && (
        <div style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}>
          {hasNativeBboxes
            ? blocks.map((blk, idx) => {
                if (!blk.bbox) return null;
                const isSel = selectedBlockId === blk.id;
                const st = BLOCK_STYLES[blk.block_type] || BLOCK_STYLES.paragraph;
                const color = isSel ? '#F97316' : st.border;
                return (
                  <div
                    key={blk.id || idx}
                    title={`${blk.block_type}: ${(blk.text || '').slice(0, 60)}`}
                    onClick={() => onSelectBlock?.(blk.id, canonicalPage.page_number)}
                    style={{
                      position: 'absolute',
                      left: `${blk.bbox.x0 * scale}px`,
                      top: `${blk.bbox.y0 * scale}px`,
                      width: `${Math.max(4, (blk.bbox.x1 - blk.bbox.x0) * scale)}px`,
                      height: `${Math.max(4, (blk.bbox.y1 - blk.bbox.y0) * scale)}px`,
                      border: `${isSel ? 2 : 1}px solid ${color}`,
                      backgroundColor: isSel ? 'rgba(249, 115, 22, 0.16)' : st.bg,
                      pointerEvents: 'auto',
                      cursor: 'pointer',
                      boxSizing: 'border-box',
                    }}
                  />
                );
              })
            : derivedBoxes.map((bx, idx) => {
                const isSel = selectedBlockId === bx.id;
                const st = BLOCK_STYLES[bx.kind] || BLOCK_STYLES.paragraph;
                return (
                  <div
                    key={`${bx.id}-${idx}`}
                    title={bx.title}
                    onClick={() => onSelectBlock?.(bx.id, canonicalPage?.page_number)}
                    style={{
                      position: 'absolute',
                      left: `${bx.left}px`,
                      top: `${bx.top}px`,
                      width: `${bx.width}px`,
                      height: `${bx.height}px`,
                      border: `${isSel ? 2 : 1}px solid ${isSel ? '#F97316' : st.border}`,
                      backgroundColor: isSel ? 'rgba(249, 115, 22, 0.22)' : st.bg,
                      borderRadius: '2px',
                      pointerEvents: 'auto',
                      cursor: 'pointer',
                      boxSizing: 'border-box',
                    }}
                  />
                );
              })}
        </div>
      )}
    </div>
  );
}

export function PdfThumbnail({ pageProxy, width = 82 }) {
  const canvasRef = useRef(null);

  useEffect(() => {
    if (!pageProxy) return;
    let cancelled = false;
    const baseVp = pageProxy.getViewport({ scale: 1 });
    const thumbScale = width / Math.max(1, baseVp.width);
    const viewport = pageProxy.getViewport({ scale: thumbScale });
    const canvas = canvasRef.current;
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(viewport.width * dpr);
    canvas.height = Math.floor(viewport.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const task = pageProxy.render({ canvasContext: ctx, viewport });
    task.promise.catch(() => {});
    return () => {
      cancelled = true;
      try { task.cancel(); } catch {}
    };
  }, [pageProxy, width]);

  return (
    <canvas
      ref={canvasRef}
      style={{ width: '100%', height: '100%', display: 'block', objectFit: 'contain' }}
    />
  );
}

export default function PdfOverlayViewer({
  fileHref,
  pdfData = null,
  structuredDoc,
  claims = [],
  zoomPct = 100,
  showOverlay = false,
  selectedBlockId = null,
  onSelectBlock = null,
  onPagesLoaded = null,
  onActivePageChange = null,
  pageRefs = null,
  background = '#F7F5F0',
}) {
  const [pdfPages, setPdfPages] = useState([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const scrollRef = useRef(null);
  const localPageRefs = useRef([]);
  const effectivePageRefs = pageRefs || localPageRefs;
  const scale = zoomPct / 100;

  useEffect(() => {
    let cancelled = false;
    let activeTask = null;
    setLoading(true);
    setError('');

    (async () => {
      try {
        let dataBytes = pdfData;
        if (!dataBytes) {
          const res = await fetch(fileHref);
          if (!res.ok) throw new Error(`HTTP ${res.status} loading PDF`);
          const buf = await res.arrayBuffer();
          dataBytes = new Uint8Array(buf);
        }
        if (cancelled) return;
        // Clone bytes so pdf.js transferring the ArrayBuffer to its Worker never detaches React state (e.g. in StrictMode)
        activeTask = pdfjsLib.getDocument({ data: dataBytes.slice() });
        const pdf = await activeTask.promise;
        const list = [];
        for (let i = 1; i <= pdf.numPages; i++) {
          list.push(await pdf.getPage(i));
        }
        if (!cancelled) {
          setPdfPages(list);
          onPagesLoaded?.(list);
          setLoading(false);
        }
      } catch (err) {
        if (!cancelled) {
          console.error('PdfOverlayViewer load error:', err);
          setError(err?.message || 'Failed to render PDF with pdf.js');
          onPagesLoaded?.([]);
          setLoading(false);
        }
      }
    })();

    return () => {
      cancelled = true;
      try { activeTask?.destroy(); } catch {}
    };
  }, [fileHref, pdfData]);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el || pdfPages.length === 0 || !onActivePageChange) return;
    let lastPage = -1;
    const onScroll = () => {
      const containerRect = el.getBoundingClientRect();
      const thresholdY = containerRect.top + el.clientHeight * 0.35;
      let found = 1;
      for (let i = 0; i < pdfPages.length; i++) {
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
  }, [pdfPages.length, onActivePageChange, effectivePageRefs]);

  if (loading) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#64748B', fontSize: '0.84rem' }}>
        Rendering original PDF pages...
      </div>
    );
  }

  if (error) {
    return (
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', color: '#64748B', fontSize: '0.84rem', gap: '8px', padding: '24px' }}>
        <div style={{ fontWeight: 700, color: '#0F172A' }}>Unable to render original PDF preview</div>
        <div style={{ fontSize: '0.76rem' }}>{error}</div>
      </div>
    );
  }

  return (
    <div ref={scrollRef} style={{ flex: 1, minHeight: 0, overflow: 'auto', background, padding: '18px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '12px' }}>
      {showOverlay && (
        <div
          style={{
            position: 'sticky',
            top: 0,
            zIndex: 10,
            display: 'inline-flex',
            alignItems: 'center',
            gap: '12px',
            padding: '5px 12px',
            borderRadius: '999px',
            background: 'rgba(255, 255, 255, 0.95)',
            border: '1px solid #E2E8F0',
            boxShadow: '0 2px 8px rgba(15, 23, 42, 0.14)',
            fontSize: '0.70rem',
            fontWeight: 600,
            color: '#334155',
          }}
        >
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ width: 9, height: 9, borderRadius: 2, background: 'rgba(234, 88, 12, 0.25)', border: '1px solid #EA580C' }} />
            Headings
          </span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ width: 9, height: 9, borderRadius: 2, background: 'rgba(37, 99, 235, 0.22)', border: '1px solid #2563EB' }} />
            Tables
          </span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
            <span style={{ width: 9, height: 9, borderRadius: 2, background: 'rgba(245, 158, 11, 0.30)', border: '1px solid #D97706' }} />
            Claims
          </span>
        </div>
      )}
      {pdfPages.map((pg, idx) => (
        <div
          key={`pdfjs-p-${idx + 1}`}
          ref={(el) => {
            effectivePageRefs.current[idx] = el;
          }}
        >
          <PdfCanvasPage
            pageProxy={pg}
            scale={scale}
            canonicalPage={structuredDoc?.pages?.[idx]}
            claims={claims}
            showOverlay={showOverlay}
            selectedBlockId={selectedBlockId}
            onSelectBlock={onSelectBlock}
          />
        </div>
      ))}
    </div>
  );
}
