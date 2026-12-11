import React from 'react';
import { Image as ImageIcon } from 'lucide-react';

export default function ImageOcrViewer({ title, fileHref, structuredDoc }) {
  const ocrBlocks = (structuredDoc?.structure || []).filter((b) => b.block_type !== 'image' && b.text);
  const avgConf = structuredDoc?.pages?.[0]?.ocr_confidence;

  return (
    <div style={{ display: 'flex', flex: 1, minHeight: 0, background: '#F7F5F0', padding: '18px', gap: '18px', overflow: 'auto', flexWrap: 'wrap' }}>
      {/* Original Image Preview */}
      <div
        style={{
          flex: '1 1 420px',
          background: '#FFFFFF',
          border: '1px solid #E2E8F0',
          borderRadius: '8px',
          padding: '16px',
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          minHeight: '360px',
        }}
      >
        {fileHref ? (
          <img
            src={fileHref}
            alt={title || 'Document image'}
            style={{ maxWidth: '100%', maxHeight: '640px', objectFit: 'contain', borderRadius: '4px' }}
          />
        ) : (
          <div style={{ color: '#94A3B8', textAlign: 'center' }}>
            <ImageIcon size={32} style={{ marginBottom: '6px' }} />
            <div>Original image preview unavailable</div>
          </div>
        )}
      </div>

      {/* OCR Extracted Text Panel */}
      <div
        style={{
          flex: '1 1 320px',
          background: '#FFFFFF',
          border: '1px solid #E2E8F0',
          borderRadius: '8px',
          padding: '16px',
          display: 'flex',
          flexDirection: 'column',
          gap: '10px',
          maxHeight: '680px',
          overflowY: 'auto',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid #E2E8F0', paddingBottom: '8px' }}>
          <span style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0F172A' }}>Local OCR Extracted Text</span>
          {avgConf > 0 && (
            <span style={{ fontSize: '0.70rem', fontWeight: 700, color: '#15803D', background: '#DCFCE7', padding: '2px 8px', borderRadius: '999px' }}>
              Confidence: {Math.round(avgConf * 100)}%
            </span>
          )}
        </div>
        {ocrBlocks.length === 0 ? (
          <div style={{ fontSize: '0.78rem', color: '#64748B' }}>No OCR text detected in this image.</div>
        ) : (
          ocrBlocks.map((b, idx) => (
            <div key={b.id || idx} style={{ fontSize: '0.80rem', color: '#1E293B', lineHeight: 1.5, padding: '6px 8px', background: '#F8FAFC', borderRadius: '6px', border: '1px solid #F1F5F9' }}>
              {b.text}
            </div>
          ))
        )}
      </div>
    </div>
  );
}
