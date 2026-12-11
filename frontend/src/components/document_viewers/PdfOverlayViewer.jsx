import React, { useEffect, useRef, useState } from 'react';
import * as pdfjsLib from 'pdfjs-dist';

pdfjsLib.GlobalWorkerOptions.workerSrc = new URL(
  'pdfjs-dist/build/pdf.worker.min.mjs',
  import.meta.url
).toString();

function PdfCanvasPage({ pageProxy, scale, canonicalPage, showOverlay, selectedBlockId, onSelectBlock }) {
  const canvasRef = useRef(null);
  const [dims, setDims] = useState({ width: 595 * scale, height: 842 * scale });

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
          {blocks.map((blk, idx) => {
            if (!blk.bbox) return null;
            const isSel = selectedBlockId === blk.id;
            const color =
              isSel
                ? '#F97316'
                : blk.block_type === 'heading'
                  ? '#EA580C'
                  : blk.block_type === 'table'
                    ? '#2563EB'
                    : '#10B981';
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
                  backgroundColor: isSel ? 'rgba(249, 115, 22, 0.16)' : 'rgba(15, 23, 42, 0.03)',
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

export default function PdfOverlayViewer({
  fileHref,
  structuredDoc,
  zoomPct = 100,
  showOverlay = false,
  selectedBlockId = null,
  onSelectBlock = null,
}) {
  const [pdfPages, setPdfPages] = useState([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const scale = zoomPct / 100;

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError('');
    const loadingTask = pdfjsLib.getDocument(fileHref);
    loadingTask.promise
      .then(async (pdf) => {
        const list = [];
        for (let i = 1; i <= pdf.numPages; i++) {
          list.push(await pdf.getPage(i));
        }
        if (!cancelled) {
          setPdfPages(list);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || 'Failed to render PDF with pdf.js');
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
      try { loadingTask.destroy(); } catch {}
    };
  }, [fileHref]);

  if (loading) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#64748B', fontSize: '0.84rem' }}>
        Rendering original PDF pages...
      </div>
    );
  }

  if (error) {
    return (
      <iframe
        src={fileHref}
        title="Original PDF"
        style={{ width: '100%', height: '100%', border: 'none' }}
      />
    );
  }

  return (
    <div style={{ flex: 1, minHeight: 0, overflow: 'auto', background: '#525659', padding: '18px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '12px' }}>
      {pdfPages.map((pg, idx) => (
        <PdfCanvasPage
          key={`pdfjs-p-${idx + 1}`}
          pageProxy={pg}
          scale={scale}
          canonicalPage={structuredDoc?.pages?.[idx]}
          showOverlay={showOverlay}
          selectedBlockId={selectedBlockId}
          onSelectBlock={onSelectBlock}
        />
      ))}
    </div>
  );
}
