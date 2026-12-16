import React, { useState } from 'react';
import { ChevronLeft, ChevronRight, Presentation } from 'lucide-react';

export default function SlideDeckViewer({ structuredDoc }) {
  const allBlocks = structuredDoc?.structure || [];
  const slides = [];
  let current = null;

  for (const blk of allBlocks) {
    if (blk.block_type === 'slide') {
      current = {
        number: blk.slide_number || slides.length + 1,
        title: blk.text || `Slide ${slides.length + 1}`,
        items: [],
      };
      slides.push(current);
    } else if (current) {
      current.items.push(blk);
    }
  }

  const [activeIdx, setActiveIdx] = useState(0);

  if (slides.length === 0) {
    return (
      <div style={{ padding: '40px', textAlign: 'center', color: '#64748B', fontSize: '0.84rem' }}>
        <Presentation size={28} color="#94A3B8" style={{ margin: '0 auto 8px auto', display: 'block' }} />
        No slide content extracted.
      </div>
    );
  }

  const slide = slides[Math.min(activeIdx, slides.length - 1)];

  return (
    <div style={{ display: 'flex', flex: 1, minHeight: 0, background: '#F1F3F4' }}>
      {/* Slide Thumbnails */}
      <div
        style={{
          width: '180px',
          background: '#FFFFFF',
          borderRight: '1px solid #E2E8F0',
          overflowY: 'auto',
          padding: '12px',
          display: 'flex',
          flexDirection: 'column',
          gap: '10px',
        }}
      >
        {slides.map((s, idx) => {
          const active = idx === activeIdx;
          return (
            <button
              key={s.number}
              type="button"
              onClick={() => setActiveIdx(idx)}
              style={{
                textAlign: 'left',
                padding: '10px',
                borderRadius: '6px',
                border: active ? '2px solid #F97316' : '1px solid #E2E8F0',
                background: active ? '#FFF7ED' : '#FFFFFF',
                cursor: 'pointer',
              }}
            >
              <div style={{ fontSize: '0.68rem', fontWeight: 700, color: active ? '#C2410C' : '#94A3B8', marginBottom: '4px' }}>
                Slide {s.number}
              </div>
              <div style={{ fontSize: '0.75rem', fontWeight: 700, color: '#0F172A', lineHeight: 1.3 }}>
                {s.title}
              </div>
            </button>
          );
        })}
      </div>

      {/* Active 16:9 Slide Canvas */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', padding: '24px', overflow: 'auto' }}>
        <div
          style={{
            width: '100%',
            maxWidth: '820px',
            minHeight: '460px',
            background: '#FFFFFF',
            border: '1px solid #E2E8F0',
            borderRadius: '8px',
            boxShadow: '0 6px 24px rgba(15, 23, 42, 0.08)',
            padding: '36px 44px',
            boxSizing: 'border-box',
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'space-between',
          }}
        >
          <div>
            <div style={{ fontSize: '0.72rem', fontWeight: 700, color: '#EA580C', marginBottom: '6px' }}>
              SLIDE {slide.number} OF {slides.length}
            </div>
            <h2 style={{ fontSize: '1.35rem', fontWeight: 800, color: '#0F172A', margin: '0 0 20px 0', paddingBottom: '12px', borderBottom: '2px solid #F1F5F9' }}>
              {slide.title}
            </h2>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              {slide.items.map((item, idx) => {
                if (item.block_type === 'table' && item.table_data) {
                  const hdrs = item.table_data.headers || [];
                  const rows = item.table_data.rows || [];
                  return (
                    <table key={item.id || idx} style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.8rem', marginTop: '8px' }}>
                      <thead>
                        <tr>
                          {hdrs.map((h, hi) => (
                            <th key={hi} style={{ border: '1px solid #CBD5E1', background: '#F8FAFC', padding: '6px 10px', textAlign: 'left' }}>{h}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((r, ri) => (
                          <tr key={ri}>
                            {r.map((c, ci) => (
                              <td key={ci} style={{ border: '1px solid #E2E8F0', padding: '6px 10px' }}>{c}</td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  );
                }
                return (
                  <div
                    key={item.id || idx}
                    style={{
                      paddingLeft: `${(item.indentation || 0) * 20}px`,
                      fontSize: '0.92rem',
                      color: '#1E293B',
                      lineHeight: 1.55,
                      display: 'flex',
                      gap: '8px',
                    }}
                  >
                    {item.block_type === 'list_item' && <span style={{ color: '#F97316', fontWeight: 700 }}>•</span>}
                    <span>{item.text}</span>
                  </div>
                );
              })}
            </div>
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '24px' }}>
            <button
              type="button"
              disabled={activeIdx <= 0}
              onClick={() => setActiveIdx((i) => Math.max(0, i - 1))}
              style={{ padding: '6px 12px', borderRadius: '6px', border: '1px solid #CBD5E1', background: '#FFFFFF', cursor: activeIdx <= 0 ? 'not-allowed' : 'pointer', display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '0.76rem', fontWeight: 600 }}
            >
              <ChevronLeft size={14} /> Prev
            </button>
            <button
              type="button"
              disabled={activeIdx >= slides.length - 1}
              onClick={() => setActiveIdx((i) => Math.min(slides.length - 1, i + 1))}
              style={{ padding: '6px 12px', borderRadius: '6px', border: '1px solid #CBD5E1', background: '#FFFFFF', cursor: activeIdx >= slides.length - 1 ? 'not-allowed' : 'pointer', display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '0.76rem', fontWeight: 600 }}
            >
              Next <ChevronRight size={14} />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
