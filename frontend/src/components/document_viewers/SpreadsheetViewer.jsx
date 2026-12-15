import React, { useState } from 'react';
import { Table2, Search } from 'lucide-react';

function colLetter(idx) {
  let s = '';
  let n = idx + 1;
  while (n > 0) {
    const rem = (n - 1) % 26;
    s = String.fromCharCode(65 + rem) + s;
    n = Math.floor((n - 1) / 26);
  }
  return s;
}

export default function SpreadsheetViewer({ structuredDoc }) {
  const tables = structuredDoc?.tables || [];
  const [activeSheetIdx, setActiveSheetIdx] = useState(0);
  const [filterQuery, setFilterQuery] = useState('');

  if (tables.length === 0) {
    return (
      <div style={{ padding: '40px', textAlign: 'center', color: '#64748B', fontSize: '0.84rem' }}>
        <Table2 size={28} color="#94A3B8" style={{ margin: '0 auto 8px auto', display: 'block' }} />
        No worksheet data available.
      </div>
    );
  }

  const activeTable = tables[Math.min(activeSheetIdx, tables.length - 1)];
  const headers = activeTable.headers || [];
  const allRows = activeTable.rows || [];
  const q = filterQuery.trim().toLowerCase();
  const visibleRows = q
    ? allRows.filter((row) => row.some((cell) => String(cell || '').toLowerCase().includes(q)))
    : allRows;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, background: '#F8FAFC' }}>
      {/* Sheet Tabs & Filter Bar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '12px',
          padding: '8px 16px',
          background: '#FFFFFF',
          borderBottom: '1px solid #E2E8F0',
          flexWrap: 'wrap',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', overflowX: 'auto' }}>
          {tables.map((tbl, idx) => {
            const label = tbl.sheet_name || `Sheet ${idx + 1}`;
            const isActive = idx === activeSheetIdx;
            return (
              <button
                key={tbl.id || idx}
                type="button"
                onClick={() => setActiveSheetIdx(idx)}
                style={{
                  padding: '5px 12px',
                  fontSize: '0.76rem',
                  fontWeight: isActive ? 700 : 600,
                  borderRadius: '6px',
                  border: `1px solid ${isActive ? '#FDBA74' : '#E2E8F0'}`,
                  background: isActive ? '#FFF7ED' : '#FFFFFF',
                  color: isActive ? '#C2410C' : '#475569',
                  cursor: 'pointer',
                  whiteSpace: 'nowrap',
                }}
              >
                {label}
              </button>
            );
          })}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
            <Search size={13} color="#94A3B8" style={{ position: 'absolute', left: '8px' }} />
            <input
              type="text"
              placeholder="Filter rows..."
              value={filterQuery}
              onChange={(e) => setFilterQuery(e.target.value)}
              style={{
                padding: '4px 10px 4px 26px',
                fontSize: '0.75rem',
                border: '1px solid #CBD5E1',
                borderRadius: '6px',
                outline: 'none',
                width: '180px',
              }}
            />
          </div>
          <span style={{ fontSize: '0.72rem', color: '#64748B', whiteSpace: 'nowrap' }}>
            {visibleRows.length} row{visibleRows.length === 1 ? '' : 's'} × {headers.length} col{headers.length === 1 ? '' : 's'}
          </span>
        </div>
      </div>

      {/* Spreadsheet Grid */}
      <div style={{ flex: 1, minHeight: 0, overflow: 'auto', padding: '14px 16px' }}>
        <table
          style={{
            width: '100%',
            borderCollapse: 'collapse',
            background: '#FFFFFF',
            fontSize: '0.76rem',
            boxShadow: '0 1px 4px rgba(15, 23, 42, 0.06)',
          }}
        >
          <thead>
            <tr>
              <th
                style={{
                  width: '40px',
                  background: '#F1F5F9',
                  border: '1px solid #CBD5E1',
                  padding: '6px',
                  color: '#64748B',
                  fontWeight: 700,
                  textAlign: 'center',
                }}
              >
                #
              </th>
              {headers.map((_, cIdx) => (
                <th
                  key={`col-${cIdx}`}
                  style={{
                    background: '#F1F5F9',
                    border: '1px solid #CBD5E1',
                    padding: '4px 8px',
                    color: '#64748B',
                    fontWeight: 700,
                    textAlign: 'center',
                    fontSize: '0.68rem',
                  }}
                >
                  {colLetter(cIdx)}
                </th>
              ))}
            </tr>
            <tr>
              <th
                style={{
                  background: '#F8FAFC',
                  border: '1px solid #CBD5E1',
                  padding: '6px',
                  color: '#475569',
                  fontWeight: 700,
                  textAlign: 'center',
                }}
              >
                1
              </th>
              {headers.map((h, hIdx) => (
                <th
                  key={`hdr-${hIdx}`}
                  style={{
                    background: '#F8FAFC',
                    border: '1px solid #CBD5E1',
                    padding: '7px 10px',
                    color: '#0F172A',
                    fontWeight: 700,
                    textAlign: 'left',
                  }}
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visibleRows.slice(0, 500).map((row, rIdx) => (
              <tr key={`r-${rIdx}`}>
                <td
                  style={{
                    background: '#F8FAFC',
                    border: '1px solid #E2E8F0',
                    padding: '6px',
                    color: '#64748B',
                    textAlign: 'center',
                    fontWeight: 600,
                  }}
                >
                  {rIdx + 2}
                </td>
                {headers.map((_, cIdx) => (
                  <td
                    key={`c-${cIdx}`}
                    style={{
                      border: '1px solid #E2E8F0',
                      padding: '6px 10px',
                      color: '#1E293B',
                      verticalAlign: 'top',
                    }}
                  >
                    {row[cIdx] ?? ''}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
