import React, { useState } from 'react';
import { Copy, Check, Eye, Code2 } from 'lucide-react';
import {
  buildSourceReference,
  cleanCellToken,
  copyToClipboard,
  formatReadableClaim,
  humanizePredicate,
  parsePipeRow,
} from '../utils/claimDisplay';

/**
 * Three-section claim inspector with Readable view | Raw / Source toggle and copy actions.
 * Keeps readable formatting strictly display-only; raw view always exposes exact stored data.
 */
export default function ClaimInspectorView({
  claimId,
  rawClaimText = '',
  evidenceSnippet = '',
  subject = '',
  predicate = '',
  object = '',
  modality = 'UNSPECIFIED',
  claimType = 'General',
  status = 'candidate',
  reviewState = 'Pending review',
  documentTitle = '',
  page = null,
  section = '',
  trustPercent = null,
  onCopyFeedback = null,
}) {
  const [viewMode, setViewMode] = useState('readable'); // 'readable' | 'raw'
  const [copiedKey, setCopiedKey] = useState(null);

  const exactClaim = rawClaimText || evidenceSnippet || '';
  const exactEvidence = evidenceSnippet || rawClaimText || '';
  const pipeCells = parsePipeRow(exactEvidence);
  const readableClaim = formatReadableClaim({
    claimText: exactClaim,
    subject,
    predicate,
    object,
  });

  const handleCopy = async (key, text, label) => {
    const ok = await copyToClipboard(text);
    if (ok) {
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1800);
      onCopyFeedback?.(`Copied ${label}`);
    }
  };

  const fullSourceRef = buildSourceReference({
    documentTitle,
    page,
    section,
    claimId,
  });

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      {/* Top Bar: Readable view | Raw / Source toggle + Quick Copy buttons */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
        <div
          role="tablist"
          aria-label="Claim view mode"
          style={{
            display: 'inline-flex',
            background: '#F1F5F9',
            padding: '2px',
            borderRadius: '6px',
            border: '1px solid #E2E8F0',
          }}
        >
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === 'readable'}
            onClick={() => setViewMode('readable')}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '5px',
              padding: '4px 10px',
              fontSize: '0.73rem',
              fontWeight: 600,
              border: 'none',
              borderRadius: '4px',
              cursor: 'pointer',
              background: viewMode === 'readable' ? '#FFFFFF' : 'transparent',
              color: viewMode === 'readable' ? '#0F172A' : '#64748B',
              boxShadow: viewMode === 'readable' ? '0 1px 2px rgba(15,23,42,0.06)' : 'none',
            }}
          >
            <Eye size={13} />
            Readable view
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === 'raw'}
            onClick={() => setViewMode('raw')}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '5px',
              padding: '4px 10px',
              fontSize: '0.73rem',
              fontWeight: 600,
              border: 'none',
              borderRadius: '4px',
              cursor: 'pointer',
              background: viewMode === 'raw' ? '#FFFFFF' : 'transparent',
              color: viewMode === 'raw' ? '#0F172A' : '#64748B',
              boxShadow: viewMode === 'raw' ? '0 1px 2px rgba(15,23,42,0.06)' : 'none',
            }}
          >
            <Code2 size={13} />
            Raw / Source
          </button>
        </div>

        <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
          {claimId && (
            <button
              type="button"
              onClick={() => handleCopy('claimId', claimId, 'Claim ID')}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                fontSize: '0.70rem',
                fontWeight: 600,
                color: '#475569',
                background: '#FFFFFF',
                border: '1px solid #CBD5E1',
                borderRadius: '4px',
                padding: '3px 8px',
                cursor: 'pointer',
              }}
              title={`Copy Claim ID: ${claimId}`}
            >
              {copiedKey === 'claimId' ? <Check size={12} color="#16A34A" /> : <Copy size={12} />}
              Copy Claim ID
            </button>
          )}
          {exactEvidence && (
            <button
              type="button"
              onClick={() => handleCopy('evidence', exactEvidence, 'Evidence snippet')}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                fontSize: '0.70rem',
                fontWeight: 600,
                color: '#475569',
                background: '#FFFFFF',
                border: '1px solid #CBD5E1',
                borderRadius: '4px',
                padding: '3px 8px',
                cursor: 'pointer',
              }}
              title="Copy exact evidence snippet"
            >
              {copiedKey === 'evidence' ? <Check size={12} color="#16A34A" /> : <Copy size={12} />}
              Copy Evidence
            </button>
          )}
          {fullSourceRef && (
            <button
              type="button"
              onClick={() => handleCopy('sourceRef', fullSourceRef, 'Source reference')}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                fontSize: '0.70rem',
                fontWeight: 600,
                color: '#475569',
                background: '#FFFFFF',
                border: '1px solid #CBD5E1',
                borderRadius: '4px',
                padding: '3px 8px',
                cursor: 'pointer',
              }}
              title="Copy full source reference"
            >
              {copiedKey === 'sourceRef' ? <Check size={12} color="#16A34A" /> : <Copy size={12} />}
              Copy Ref
            </button>
          )}
        </div>
      </div>

      {viewMode === 'readable' ? (
        <>
          {/* Section 1: Readable claim */}
          <div>
            <div style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0F172A', marginBottom: '5px' }}>
              Readable claim
            </div>
            <div
              style={{
                fontSize: '0.82rem',
                lineHeight: 1.5,
                color: '#0F172A',
                fontWeight: 500,
                background: '#F8FAFC',
                border: '1px solid #E2E8F0',
                borderRadius: '6px',
                padding: '8px 10px',
                wordBreak: 'break-word',
              }}
            >
              {readableClaim}
            </div>
          </div>

          {/* Section 2: Structured fields */}
          <div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '6px' }}>
              <span style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0F172A' }}>
                Structured fields
              </span>
              {typeof trustPercent === 'number' && (
                <span
                  style={{
                    fontSize: '0.75rem',
                    fontWeight: 600,
                    color: trustPercent >= 90 ? '#15803D' : trustPercent >= 75 ? '#D97706' : '#DC2626',
                  }}
                >
                  Trust Score {trustPercent}%
                </span>
              )}
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '6px 12px', fontSize: '0.74rem' }}>
              <div><span style={{ color: '#64748B' }}>Subject: </span><span style={{ color: '#0F172A' }}>{cleanCellToken(subject) || '—'}</span></div>
              <div title={predicate || ''}><span style={{ color: '#64748B' }}>Relation: </span><span style={{ color: '#0F172A' }}>{humanizePredicate(predicate)}</span></div>
              <div style={{ gridColumn: '1 / -1' }}><span style={{ color: '#64748B' }}>Object: </span><span style={{ color: '#0F172A' }}>{cleanCellToken(object) || '—'}</span></div>
              <div><span style={{ color: '#64748B' }}>Modality: </span><span style={{ color: '#0F172A' }}>{modality || 'UNSPECIFIED'}</span></div>
              <div><span style={{ color: '#64748B' }}>Claim type: </span><span style={{ color: '#0F172A' }}>{claimType || 'General'}</span></div>
              <div><span style={{ color: '#64748B' }}>Status: </span><span style={{ color: '#0F172A' }}>{status || 'candidate'}</span></div>
              <div><span style={{ color: '#64748B' }}>Review state: </span><span style={{ color: '#0F172A' }}>{reviewState || 'Pending review'}</span></div>
            </div>
          </div>

          {/* Section 3: Source evidence */}
          <div>
            <div style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0F172A', marginBottom: '5px' }}>
              Source evidence
            </div>
            <div style={{ fontSize: '0.73rem', color: '#475569', display: 'flex', flexWrap: 'wrap', gap: '10px', marginBottom: '6px' }}>
              <span><strong>Document:</strong> {documentTitle || '—'}</span>
              <span><strong>Page:</strong> {page != null && page !== '' ? page : '—'}</span>
              <span><strong>Section:</strong> {section || '—'}</span>
            </div>
            {pipeCells ? (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                {pipeCells.map((cell, idx) => (
                  <span
                    key={idx}
                    style={{
                      fontSize: '0.73rem',
                      color: '#1E293B',
                      background: '#F1F5F9',
                      border: '1px solid #CBD5E1',
                      borderRadius: '5px',
                      padding: '3px 8px',
                    }}
                  >
                    {cell}
                  </span>
                ))}
              </div>
            ) : (
              <div style={{ fontSize: '0.75rem', lineHeight: 1.5, color: '#334155', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                {exactEvidence || '—'}
              </div>
            )}
          </div>
        </>
      ) : (
        /* Raw / Source Audit View (unmodified, untruncated) */
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: '0.74rem' }}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '6px 12px', background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: '6px', padding: '8px 10px' }}>
            <div><span style={{ color: '#64748B' }}>Claim ID: </span><code style={{ color: '#0F172A' }}>{claimId || '—'}</code></div>
            <div><span style={{ color: '#64748B' }}>Extraction key: </span><code style={{ color: '#0F172A' }}>{predicate || '—'}</code></div>
            <div><span style={{ color: '#64748B' }}>Status: </span><span style={{ color: '#0F172A' }}>{status || '—'}</span></div>
            <div><span style={{ color: '#64748B' }}>Review state: </span><span style={{ color: '#0F172A' }}>{reviewState || '—'}</span></div>
            <div><span style={{ color: '#64748B' }}>Document: </span><span style={{ color: '#0F172A' }}>{documentTitle || '—'}</span></div>
            <div><span style={{ color: '#64748B' }}>Page / Section: </span><span style={{ color: '#0F172A' }}>{page != null && page !== '' ? `p.${page}` : '—'}{section ? ` • ${section}` : ''}</span></div>
          </div>

          <div>
            <div style={{ fontSize: '0.73rem', fontWeight: 700, color: '#0F172A', marginBottom: '4px' }}>
              Original extracted claim
            </div>
            <pre
              style={{
                margin: 0,
                padding: '8px 10px',
                background: '#0F172A',
                color: '#E2E8F0',
                borderRadius: '6px',
                fontSize: '0.72rem',
                fontFamily: 'monospace',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
                maxHeight: '140px',
                overflowY: 'auto',
              }}
            >
              {exactClaim || '—'}
            </pre>
          </div>

          <div>
            <div style={{ fontSize: '0.73rem', fontWeight: 700, color: '#0F172A', marginBottom: '4px' }}>
              Evidence snippet (exact source)
            </div>
            <pre
              style={{
                margin: 0,
                padding: '8px 10px',
                background: '#0F172A',
                color: '#E2E8F0',
                borderRadius: '6px',
                fontSize: '0.72rem',
                fontFamily: 'monospace',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
                maxHeight: '180px',
                overflowY: 'auto',
              }}
            >
              {exactEvidence || '—'}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}
