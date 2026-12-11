import React, { useEffect, useRef } from 'react';

export default function FaithfulHtmlViewer({
  structuredDoc,
  zoomPct = 100,
  selectedBlockId = null,
  onSelectBlock = null,
}) {
  const pages = structuredDoc?.pages || [];
  const scale = zoomPct / 100;
  const blockRefs = useRef({});

  useEffect(() => {
    if (selectedBlockId && blockRefs.current[selectedBlockId]) {
      blockRefs.current[selectedBlockId].scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [selectedBlockId]);

  if (pages.length === 0) {
    return (
      <div style={{ padding: '40px', textAlign: 'center', color: '#64748B', fontSize: '0.84rem' }}>
        No page geometry available for Faithful HTML rendering.
      </div>
    );
  }

  return (
    <div style={{ flex: 1, minHeight: 0, overflow: 'auto', background: '#F7F5F0', padding: '18px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '14px' }}>
      {pages.map((page) => {
        const pw = page.width || 595;
        const ph = page.height || 842;
        const blocks = page.blocks || [];

        return (
          <div
            key={`faithful-p-${page.page_number}`}
            style={{
              width: `${Math.round(pw * scale)}px`,
              height: `${Math.round(ph * scale)}px`,
              flexShrink: 0,
              overflow: 'hidden',
              position: 'relative',
            }}
          >
            <div
              style={{
                width: `${pw}px`,
                height: `${ph}px`,
                transform: scale !== 1 ? `scale(${scale})` : 'none',
                transformOrigin: 'top left',
                background: '#FFFFFF',
                border: '1px solid #E2E8F0',
                boxShadow: '0 2px 10px rgba(15, 23, 42, 0.08)',
                position: 'relative',
                overflow: 'hidden',
              }}
            >
              {/* Image placeholder boxes */}
              {(page.images || []).map((img) =>
                img.bbox ? (
                  <div
                    key={img.id}
                    style={{
                      position: 'absolute',
                      left: `${img.bbox.x0}px`,
                      top: `${img.bbox.y0}px`,
                      width: `${Math.max(8, img.bbox.x1 - img.bbox.x0)}px`,
                      height: `${Math.max(8, img.bbox.y1 - img.bbox.y0)}px`,
                      border: '1px dashed #CBD5E1',
                      background: 'rgba(241, 245, 249, 0.45)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontSize: '9px',
                      color: '#64748B',
                    }}
                  >
                    {img.caption || 'Figure'}
                  </div>
                ) : null
              )}

              {/* Positioned Blocks & Spans */}
              {blocks.map((blk, idx) => {
                const isSelected = selectedBlockId === blk.id;
                const spans = blk.spans || [];
                const hasBbox = Boolean(blk.bbox);

                if (!hasBbox && spans.length === 0) {
                  return (
                    <div
                      key={blk.id || idx}
                      ref={(el) => { if (blk.id) blockRefs.current[blk.id] = el; }}
                      onClick={() => onSelectBlock?.(blk.id, page.page_number)}
                      style={{
                        padding: '6px 44px',
                        fontSize: `${blk.formatting?.font_size || 10}px`,
                        fontWeight: blk.block_type === 'heading' || blk.formatting?.bold ? 700 : 400,
                        fontFamily: blk.formatting?.web_font || 'sans-serif',
                        color: blk.formatting?.color || '#0F172A',
                        outline: isSelected ? '2px solid #F97316' : 'none',
                        cursor: 'pointer',
                      }}
                    >
                      {blk.text}
                    </div>
                  );
                }

                return (
                  <div
                    key={blk.id || idx}
                    ref={(el) => { if (blk.id) blockRefs.current[blk.id] = el; }}
                    onClick={() => onSelectBlock?.(blk.id, page.page_number)}
                    style={{
                      position: hasBbox ? 'absolute' : 'relative',
                      left: hasBbox ? `${blk.bbox.x0}px` : undefined,
                      top: hasBbox ? `${blk.bbox.y0}px` : undefined,
                      width: hasBbox ? `${Math.max(12, blk.bbox.x1 - blk.bbox.x0)}px` : undefined,
                      minHeight: hasBbox ? `${Math.max(10, blk.bbox.y1 - blk.bbox.y0)}px` : undefined,
                      backgroundColor: blk.metadata?.box_fill || undefined,
                      outline: isSelected ? '2px solid #F97316' : undefined,
                      borderRadius: isSelected ? '2px' : undefined,
                      cursor: 'pointer',
                    }}
                  >
                    {spans.length > 0 && spans.every((s) => s.bbox) ? (
                      spans.map((sp, si) => {
                        const relX = hasBbox ? sp.bbox.x0 - blk.bbox.x0 : sp.bbox.x0;
                        const relY = hasBbox ? sp.bbox.y0 - blk.bbox.y0 : sp.bbox.y0;
                        const deco = [sp.underline ? 'underline' : '', sp.strikethrough ? 'line-through' : '']
                          .filter(Boolean)
                          .join(' ');
                        const style = {
                          position: 'absolute',
                          left: `${relX}px`,
                          top: `${relY}px`,
                          fontFamily: sp.web_font || 'Liberation Sans, sans-serif',
                          fontSize: `${sp.font_size || 10}px`,
                          fontWeight: sp.bold ? 700 : 400,
                          fontStyle: sp.italic ? 'italic' : 'normal',
                          color: sp.color || '#0F172A',
                          backgroundColor: sp.highlight_color || undefined,
                          textDecoration: deco || undefined,
                          lineHeight: 1.15,
                          whiteSpace: 'pre',
                        };
                        return sp.href ? (
                          <a key={si} href={sp.href} target="_blank" rel="noopener noreferrer" style={{ ...style, color: '#2563EB' }}>
                            {sp.text}
                          </a>
                        ) : (
                          <span key={si} style={style}>
                            {sp.text}
                          </span>
                        );
                      })
                    ) : (
                      <span
                        style={{
                          fontFamily: blk.formatting?.web_font || 'Liberation Sans, sans-serif',
                          fontSize: `${blk.formatting?.font_size || 10}px`,
                          fontWeight: blk.formatting?.bold || blk.block_type === 'heading' ? 700 : 400,
                          fontStyle: blk.formatting?.italic ? 'italic' : 'normal',
                          color: blk.formatting?.color || '#0F172A',
                        }}
                      >
                        {blk.text}
                      </span>
                    )}
                  </div>
                );
              })}

              {/* AcroForm fields */}
              {(page.form_fields || []).map((fld, fi) =>
                fld.bbox ? (
                  <input
                    key={`fld-${fi}`}
                    type="text"
                    readOnly
                    value={fld.field_value || ''}
                    placeholder={fld.field_name}
                    style={{
                      position: 'absolute',
                      left: `${fld.bbox.x0}px`,
                      top: `${fld.bbox.y0}px`,
                      width: `${Math.max(24, fld.bbox.x1 - fld.bbox.x0)}px`,
                      height: `${Math.max(14, fld.bbox.y1 - fld.bbox.y0)}px`,
                      fontSize: '9px',
                      border: '1px solid #94A3B8',
                      background: '#F8FAFC',
                      padding: '0 4px',
                      boxSizing: 'border-box',
                    }}
                  />
                ) : null
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
