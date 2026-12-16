import React, { useMemo, useState } from 'react';
import { Plus, Search } from 'lucide-react';

const LIVE_CATALOG = [
  {
    id: 'github',
    name: 'GitHub',
    shortLabel: 'GitHub',
    code: 'GH',
    family: 'Version Control & Repos',
    category_label: 'Code & docs',
    description: 'Index repositories, READMEs and wikis from an org or a single repo.',
    scope: 'README, .md, .json, source files',
    default_port: null,
    badgeBg: '#F1F5F9',
    badgeColor: '#334155',
  },
  {
    id: 'mongodb_atlas',
    name: 'MongoDB Atlas',
    shortLabel: 'MongoDB',
    code: 'MG',
    family: 'Document Database',
    category_label: 'Database',
    description: 'Sync collections as searchable documents with schema discovery.',
    scope: 'Collections & JSON Documents',
    default_port: 27017,
    badgeBg: '#ECFDF5',
    badgeColor: '#059669',
  },
  {
    id: 'jira',
    name: 'Jira',
    shortLabel: 'Jira',
    code: 'JR',
    family: 'Issue Tracking',
    category_label: 'Tickets',
    description: 'Bring issues and comments from selected projects into one index.',
    scope: 'Project Issues & Acceptance Criteria',
    default_port: 443,
    badgeBg: '#EFF6FF',
    badgeColor: '#2563EB',
  },
  {
    id: 'confluence',
    name: 'Confluence',
    shortLabel: 'Confluence',
    code: 'CF',
    family: 'Enterprise Wiki',
    category_label: 'Knowledge base',
    description: 'Pull pages and attachments from the spaces you choose.',
    scope: 'Wiki Spaces, SOPs & Architecture',
    default_port: 443,
    badgeBg: '#EEF2FF',
    badgeColor: '#4F46E5',
  },
  {
    id: 'postgresql',
    name: 'PostgreSQL',
    shortLabel: 'PostgreSQL',
    code: 'PG',
    family: 'Relational Database',
    category_label: 'Database',
    description: 'Connect schemas and tables with read-only, encrypted access.',
    scope: 'Schemas, Tables & Records',
    default_port: 5432,
    badgeBg: '#EFF6FF',
    badgeColor: '#1D4ED8',
  },
  {
    id: 'slack',
    name: 'Slack',
    shortLabel: 'Slack',
    code: 'SL',
    family: 'Collaboration & Chat',
    category_label: 'Conversations',
    description: 'Index channels and thread replies with a configurable lookback.',
    scope: 'Channels, Threads & Decisions',
    default_port: null,
    badgeBg: '#F5F3FF',
    badgeColor: '#7C3AED',
  },
];

const LIVE_CONNECTOR_TYPES = [
  'github',
  'mongodb',
  'mongodb_atlas',
  'jira',
  'confluence',
  'postgresql',
  'slack',
  'slack_channel',
  'slack_workspace',
];

function getProviderMeta(sourceType) {
  const st = (sourceType || '').toLowerCase();
  if (st === 'github') return LIVE_CATALOG[0];
  if (st === 'mongodb' || st === 'mongodb_atlas') return LIVE_CATALOG[1];
  if (st === 'jira') return LIVE_CATALOG[2];
  if (st === 'confluence') return LIVE_CATALOG[3];
  if (st === 'postgresql' || st === 'postgres') return LIVE_CATALOG[4];
  if (st.startsWith('slack')) return LIVE_CATALOG[5];
  return {
    name: sourceType || 'Connector',
    shortLabel: sourceType || 'Source',
    code: (sourceType || 'CN').slice(0, 2).toUpperCase(),
    badgeBg: '#F1F5F9',
    badgeColor: '#475569',
  };
}

function formatSyncDate(iso) {
  if (!iso) return 'Never';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'Never';
  const now = new Date();
  const isToday =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  const timeStr = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return isToday ? `Today, ${timeStr}` : d.toLocaleDateString();
}

export default function LiveConnectorsHub({
  dataSources = [],
  dbDocuments = [],
  syncingSourceId,
  onSyncSource,
  onDisconnectSource,
  onUpdateSchedule,
  onViewDocuments,
  onStartConnect,
}) {
  const [viewMode, setViewMode] = useState('all'); // 'all' | 'active' | 'catalog'
  const [statusFilter, setStatusFilter] = useState('all'); // 'all' | 'connected' | 'failed'
  const [searchQuery, setSearchQuery] = useState('');
  const [hoveredCardId, setHoveredCardId] = useState(null);

  const liveConfiguredSources = useMemo(
    () =>
      dataSources.filter((s) =>
        LIVE_CONNECTOR_TYPES.includes((s.source_type || '').toLowerCase())
      ),
    [dataSources]
  );

  const synchronizedSources = useMemo(
    () =>
      liveConfiguredSources.filter((s) =>
        Boolean(s.last_synced_at || s.connection_config?.last_successful_sync_at)
      ),
    [liveConfiguredSources]
  );

  const activeCount = useMemo(
    () =>
      liveConfiguredSources.filter(
        (s) =>
          (s.connection_config?.connection_status || s.status) === 'connected' ||
          s.status === 'active'
      ).length,
    [liveConfiguredSources]
  );

  const syncingCount = useMemo(
    () =>
      liveConfiguredSources.filter(
        (s) =>
          s.connection_config?.connection_status === 'syncing' ||
          syncingSourceId === s.id
      ).length,
    [liveConfiguredSources, syncingSourceId]
  );

  const filteredConnections = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return liveConfiguredSources.filter((src) => {
      const cfg = src.connection_config || {};
      const rawStatus = (cfg.connection_status || src.status || 'disconnected').toLowerCase();
      const isConnected = rawStatus === 'connected' || rawStatus === 'active';
      const isFailed = rawStatus === 'failed';

      if (statusFilter === 'connected' && !isConnected) return false;
      if (statusFilter === 'failed' && !isFailed) return false;

      if (!q) return true;
      return (
        (src.name || '').toLowerCase().includes(q) ||
        (src.source_type || '').toLowerCase().includes(q)
      );
    });
  }, [liveConfiguredSources, statusFilter, searchQuery]);

  const filteredCatalog = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return LIVE_CATALOG;
    return LIVE_CATALOG.filter(
      (c) =>
        c.name.toLowerCase().includes(q) ||
        c.category_label.toLowerCase().includes(q) ||
        c.description.toLowerCase().includes(q)
    );
  }, [searchQuery]);

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: '18px',
        padding: '6px 10px 28px 10px',
        width: '100%',
        boxSizing: 'border-box',
      }}
    >
      {/* 1. HEADER ROW (Title + Search + Connect CTA) */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '12px',
        }}
      >
        <div>
          <h2
            style={{
              margin: 0,
              fontSize: '1.35rem',
              fontWeight: 800,
              color: '#0F172A',
              letterSpacing: '-0.02em',
            }}
          >
            Live Connectors
          </h2>
          <p style={{ margin: '2px 0 0 0', fontSize: '0.78rem', color: '#64748B' }}>
            Encrypted connections with per-source locking and automated sync schedules.
          </p>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              backgroundColor: '#FFFFFF',
              border: '1px solid #E5E7EB',
              borderRadius: '8px',
              padding: '7px 11px',
              minWidth: '210px',
            }}
          >
            <Search size={14} color="#94A3B8" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search connectors"
              style={{
                border: 'none',
                outline: 'none',
                background: 'transparent',
                fontSize: '0.78rem',
                color: '#0F172A',
                width: '100%',
              }}
            />
          </div>

          <button
            type="button"
            onClick={() => onStartConnect?.(LIVE_CATALOG[0], 0)}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              padding: '8px 14px',
              borderRadius: '8px',
              border: 'none',
              backgroundColor: '#EA580C',
              color: '#FFFFFF',
              fontSize: '0.78rem',
              fontWeight: 600,
              cursor: 'pointer',
              transition: 'background-color 0.15s ease',
            }}
          >
            <Plus size={14} />
            Connect source
          </button>
        </div>
      </div>

      {/* 2. UNIFIED 4-COLUMN KPI STRIP */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))',
          backgroundColor: '#FFFFFF',
          border: '1px solid #E5E7EB',
          borderRadius: '12px',
          overflow: 'hidden',
        }}
      >
        {[
          { label: 'Configured', value: liveConfiguredSources.length, dotColor: null, labelColor: '#64748B' },
          { label: 'Operational', value: activeCount, dotColor: '#10B981', labelColor: '#059669' },
          { label: 'Synchronized', value: synchronizedSources.length, dotColor: null, labelColor: '#64748B' },
          { label: 'Syncing now', value: syncingCount, dotColor: '#EA580C', labelColor: '#EA580C' },
        ].map((kpi, idx) => (
          <div
            key={kpi.label}
            style={{
              padding: '14px 18px',
              borderRight: idx < 3 ? '1px solid #F1F5F9' : 'none',
              display: 'flex',
              flexDirection: 'column',
              gap: '4px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.74rem', fontWeight: 600, color: kpi.labelColor }}>
              {kpi.dotColor && (
                <span style={{ width: '6px', height: '6px', borderRadius: '50%', backgroundColor: kpi.dotColor }} />
              )}
              <span>{kpi.label}</span>
            </div>
            <div style={{ fontSize: '1.35rem', fontWeight: 800, color: '#0F172A', lineHeight: 1.2 }}>
              {kpi.value}
            </div>
          </div>
        ))}
      </div>

      {/* 3. SEGMENTED VIEW TABS + STATUS PILLS */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '10px',
        }}
      >
        <div
          style={{
            display: 'inline-flex',
            backgroundColor: '#F3F4F6',
            borderRadius: '9px',
            padding: '3px',
            gap: '2px',
          }}
        >
          {[
            { id: 'all', label: 'All' },
            { id: 'active', label: `Connections (${liveConfiguredSources.length})` },
            { id: 'catalog', label: `Catalog (${LIVE_CATALOG.length})` },
          ].map((tab) => {
            const active = viewMode === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setViewMode(tab.id)}
                style={{
                  padding: '6px 12px',
                  borderRadius: '7px',
                  border: 'none',
                  backgroundColor: active ? '#FFFFFF' : 'transparent',
                  color: active ? '#0F172A' : '#64748B',
                  fontSize: '0.76rem',
                  fontWeight: active ? 600 : 500,
                  cursor: 'pointer',
                  boxShadow: active ? '0 1px 2px rgba(15, 23, 42, 0.06)' : 'none',
                  transition: 'all 0.15s ease',
                }}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        {viewMode !== 'catalog' && (
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
            {[
              { id: 'all', label: 'Any status' },
              { id: 'connected', label: 'Connected' },
              { id: 'failed', label: 'Failed' },
            ].map((f) => {
              const active = statusFilter === f.id;
              return (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => setStatusFilter(f.id)}
                  style={{
                    padding: '5px 12px',
                    borderRadius: '999px',
                    border: `1px solid ${active ? '#FDBA74' : '#E5E7EB'}`,
                    backgroundColor: active ? '#FFF7ED' : '#FFFFFF',
                    color: active ? '#C2410C' : '#475569',
                    fontSize: '0.73rem',
                    fontWeight: active ? 600 : 500,
                    cursor: 'pointer',
                    transition: 'all 0.15s ease',
                  }}
                >
                  {f.label}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* 4. SECTION: YOUR CONNECTIONS */}
      {viewMode !== 'catalog' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
            <h3 style={{ margin: 0, fontSize: '0.92rem', fontWeight: 700, color: '#0F172A' }}>
              Your connections
            </h3>
            <span style={{ fontSize: '0.74rem', color: '#64748B' }}>
              {filteredConnections.length} {filteredConnections.length === 1 ? 'source' : 'sources'}
            </span>
          </div>

          {filteredConnections.length === 0 ? (
            <div
              style={{
                backgroundColor: '#FFFFFF',
                border: '1px dashed #CBD5E1',
                borderRadius: '12px',
                padding: '28px 20px',
                textAlign: 'center',
                fontSize: '0.78rem',
                color: '#64748B',
              }}
            >
              {liveConfiguredSources.length === 0
                ? 'No live connections configured yet. Select any provider below to connect.'
                : 'No connections match your current filter.'}
            </div>
          ) : (
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fill, minmax(290px, 1fr))',
                gap: '14px',
              }}
            >
              {filteredConnections.map((src) => {
                const cfg = src.connection_config || {};
                const rawStatus = (cfg.connection_status || src.status || 'disconnected').toLowerCase();
                const isSyncing = rawStatus === 'syncing' || syncingSourceId === src.id;
                const isFailed = rawStatus === 'failed';
                const isConnected = rawStatus === 'connected' || rawStatus === 'active';
                const statusLabel = isSyncing
                  ? 'Syncing...'
                  : isFailed
                    ? 'Failed'
                    : isConnected
                      ? 'Connected'
                      : 'Disconnected';
                const statusColor = isSyncing
                  ? '#2563EB'
                  : isFailed
                    ? '#DC2626'
                    : isConnected
                      ? '#059669'
                      : '#64748B';
                const statusBg = isSyncing
                  ? '#EFF6FF'
                  : isFailed
                    ? '#FEF2F2'
                    : isConnected
                      ? '#ECFDF5'
                      : '#F1F5F9';

                const meta = getProviderMeta(src.source_type);
                const docCount =
                  cfg.discovered_items_count ||
                  dbDocuments.filter((d) => d.source_id === src.id).length;
                const currentSchedule = cfg.schedule || 'off';
                const isHovered = hoveredCardId === src.id;

                return (
                  <div
                    key={src.id}
                    onMouseEnter={() => setHoveredCardId(src.id)}
                    onMouseLeave={() => setHoveredCardId(null)}
                    style={{
                      backgroundColor: '#FFFFFF',
                      border: `1px solid ${isFailed ? '#FECACA' : isHovered ? '#CBD5E1' : '#E5E7EB'}`,
                      borderRadius: '12px',
                      padding: '16px',
                      display: 'flex',
                      flexDirection: 'column',
                      justifyContent: 'space-between',
                      gap: '14px',
                      boxShadow: isHovered
                        ? '0 6px 16px -4px rgba(15, 23, 42, 0.08)'
                        : '0 1px 2px rgba(15, 23, 42, 0.02)',
                      transition: 'all 0.18s ease',
                    }}
                  >
                    {/* Header */}
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                      <div style={{ display: 'flex', alignItems: 'flex-start', gap: '10px', minWidth: 0 }}>
                        <span
                          style={{
                            width: '34px',
                            height: '34px',
                            borderRadius: '8px',
                            backgroundColor: meta.badgeBg,
                            color: meta.badgeColor,
                            display: 'inline-flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            fontSize: '0.74rem',
                            fontWeight: 700,
                            flexShrink: 0,
                          }}
                        >
                          {meta.code}
                        </span>
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontWeight: 700, fontSize: '0.86rem', color: '#0F172A', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {src.name}
                          </div>
                          <div style={{ marginTop: '3px', display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                            <span
                              style={{
                                fontSize: '0.67rem',
                                fontWeight: 600,
                                padding: '1px 7px',
                                borderRadius: '999px',
                                backgroundColor: statusBg,
                                color: statusColor,
                              }}
                            >
                              {statusLabel}
                            </span>
                          </div>
                          <div style={{ fontSize: '0.71rem', color: '#64748B', marginTop: '4px' }}>
                            {meta.name} · Authority {src.authority_level}%
                          </div>
                        </div>
                      </div>

                      <select
                        value={currentSchedule}
                        onChange={(e) => onUpdateSchedule?.(src.id, e.target.value)}
                        title="Sync schedule"
                        style={{
                          padding: '4px 8px',
                          fontSize: '0.72rem',
                          fontWeight: 500,
                          borderRadius: '7px',
                          border: '1px solid #E5E7EB',
                          backgroundColor: '#FFFFFF',
                          color: '#334155',
                          cursor: 'pointer',
                          flexShrink: 0,
                        }}
                      >
                        <option value="off">Manual sync</option>
                        <option value="1m">Every 1m</option>
                        <option value="10m">Every 10m</option>
                      </select>
                    </div>

                    {cfg.last_error && (
                      <div
                        style={{
                          backgroundColor: '#FEF2F2',
                          border: '1px solid #FECACA',
                          borderRadius: '8px',
                          padding: '8px 10px',
                          fontSize: '0.72rem',
                          color: '#B91C1C',
                          lineHeight: 1.4,
                        }}
                      >
                        {cfg.last_error}
                      </div>
                    )}

                    {/* Metrics */}
                    <div
                      style={{
                        display: 'grid',
                        gridTemplateColumns: 'repeat(3, 1fr)',
                        gap: '8px',
                        borderTop: '1px solid #F1F5F9',
                        borderBottom: '1px solid #F1F5F9',
                        padding: '10px 0',
                      }}
                    >
                      <div>
                        <div style={{ fontSize: '0.78rem', fontWeight: 700, color: '#0F172A' }}>
                          {docCount.toLocaleString()}
                        </div>
                        <div style={{ fontSize: '0.67rem', color: '#64748B', marginTop: '1px' }}>
                          Documents
                        </div>
                      </div>
                      <div>
                        <div style={{ fontSize: '0.78rem', fontWeight: 700, color: '#0F172A' }}>
                          {formatSyncDate(src.last_synced_at)}
                        </div>
                        <div style={{ fontSize: '0.67rem', color: '#64748B', marginTop: '1px' }}>
                          Last synced
                        </div>
                      </div>
                      <div>
                        <div style={{ fontSize: '0.78rem', fontWeight: 700, color: isSyncing ? '#2563EB' : '#0F172A' }}>
                          {isSyncing
                            ? 'In progress'
                            : cfg.next_sync_at
                              ? new Date(cfg.next_sync_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
                              : currentSchedule === 'off'
                                ? 'Off'
                                : 'Pending'}
                        </div>
                        <div style={{ fontSize: '0.67rem', color: '#64748B', marginTop: '1px' }}>
                          Next run
                        </div>
                      </div>
                    </div>

                    {/* Actions */}
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                      <div style={{ display: 'flex', gap: '8px' }}>
                        <button
                          type="button"
                          onClick={() => onSyncSource?.(src.id, src.name)}
                          disabled={isSyncing}
                          style={{
                            padding: '6px 12px',
                            borderRadius: '7px',
                            border: isSyncing ? '1px solid #E5E7EB' : 'none',
                            backgroundColor: isSyncing ? '#F8FAFC' : '#EA580C',
                            color: isSyncing ? '#475569' : '#FFFFFF',
                            fontSize: '0.74rem',
                            fontWeight: 600,
                            cursor: isSyncing ? 'wait' : 'pointer',
                            transition: 'all 0.15s ease',
                          }}
                        >
                          {isSyncing ? 'Syncing...' : isFailed ? 'Retry sync' : 'Sync now'}
                        </button>

                        <button
                          type="button"
                          onClick={() => onViewDocuments?.(src.id)}
                          style={{
                            padding: '6px 12px',
                            borderRadius: '7px',
                            border: '1px solid #E5E7EB',
                            backgroundColor: '#FFFFFF',
                            color: '#1E293B',
                            fontSize: '0.74rem',
                            fontWeight: 600,
                            cursor: 'pointer',
                          }}
                        >
                          Docs ({docCount.toLocaleString()})
                        </button>
                      </div>

                      <button
                        type="button"
                        onClick={() => onDisconnectSource?.(src.id, src.name)}
                        style={{
                          border: 'none',
                          background: 'transparent',
                          color: '#64748B',
                          fontSize: '0.72rem',
                          fontWeight: 500,
                          cursor: 'pointer',
                          padding: '4px 6px',
                        }}
                        onMouseEnter={(e) => { e.currentTarget.style.color = '#DC2626'; }}
                        onMouseLeave={(e) => { e.currentTarget.style.color = '#64748B'; }}
                      >
                        Disconnect
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* 5. SECTION: AVAILABLE INTEGRATIONS */}
      {viewMode !== 'active' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', marginTop: '4px' }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
            <h3 style={{ margin: 0, fontSize: '0.92rem', fontWeight: 700, color: '#0F172A' }}>
              Available integrations
            </h3>
            <span style={{ fontSize: '0.74rem', color: '#64748B' }}>
              {filteredCatalog.length} providers
            </span>
          </div>

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))',
              gap: '14px',
            }}
          >
            {filteredCatalog.map((connector) => {
              const existingCount = liveConfiguredSources.filter((s) => {
                const st = (s.source_type || '').toLowerCase();
                if (connector.id === 'mongodb_atlas') return st === 'mongodb' || st === 'mongodb_atlas';
                if (connector.id === 'slack') return st.startsWith('slack');
                return st === connector.id;
              }).length;
              const isHovered = hoveredCardId === `cat-${connector.id}`;

              return (
                <div
                  key={connector.id}
                  onMouseEnter={() => setHoveredCardId(`cat-${connector.id}`)}
                  onMouseLeave={() => setHoveredCardId(null)}
                  style={{
                    backgroundColor: '#FFFFFF',
                    border: `1px solid ${isHovered ? '#CBD5E1' : '#E5E7EB'}`,
                    borderRadius: '12px',
                    padding: '16px',
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'space-between',
                    gap: '12px',
                    boxShadow: isHovered
                      ? '0 6px 16px -4px rgba(15, 23, 42, 0.07)'
                      : '0 1px 2px rgba(15, 23, 42, 0.02)',
                    transition: 'all 0.18s ease',
                  }}
                >
                  <div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                        <span
                          style={{
                            width: '34px',
                            height: '34px',
                            borderRadius: '8px',
                            backgroundColor: connector.badgeBg,
                            color: connector.badgeColor,
                            display: 'inline-flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            fontSize: '0.74rem',
                            fontWeight: 700,
                            flexShrink: 0,
                          }}
                        >
                          {connector.code}
                        </span>
                        <div>
                          <div style={{ fontSize: '0.88rem', fontWeight: 700, color: '#0F172A' }}>
                            {connector.name}
                          </div>
                          <div style={{ fontSize: '0.71rem', color: '#64748B' }}>
                            {connector.category_label}
                          </div>
                        </div>
                      </div>

                      {existingCount > 0 && (
                        <span
                          style={{
                            fontSize: '0.67rem',
                            fontWeight: 600,
                            padding: '2px 8px',
                            borderRadius: '999px',
                            backgroundColor: '#ECFDF5',
                            color: '#059669',
                          }}
                        >
                          {existingCount} active
                        </span>
                      )}
                    </div>

                    <p style={{ margin: '10px 0 0 0', fontSize: '0.75rem', color: '#475569', lineHeight: 1.45 }}>
                      {connector.description}
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => onStartConnect?.(connector, existingCount)}
                    style={{
                      alignSelf: 'flex-start',
                      border: 'none',
                      background: 'transparent',
                      padding: 0,
                      color: '#EA580C',
                      fontSize: '0.76rem',
                      fontWeight: 600,
                      cursor: 'pointer',
                    }}
                  >
                    Connect {connector.shortLabel} →
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
