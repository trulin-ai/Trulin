import React, { useEffect, useMemo, useState } from 'react';
import { Plus, Search } from 'lucide-react';

const MONGODB_CONTAINED_TYPES = new Set([
  'mongodb',
  'mongo',
  'mongo_atlas',
  'mongodb_atlas',
  'mongodb_self',
  'documentdb',
  'cosmos_mongo',
]);

const MONGODB_CONTAINMENT_NOTICE =
  'MongoDB connectivity is temporarily unavailable while outbound network security qualification is completed. Existing source data is preserved.';

function isMongoContainedType(sourceType) {
  return MONGODB_CONTAINED_TYPES.has((sourceType || '').toLowerCase().trim());
}

function isConnectorContained(connector) {
  if (!connector) return false;
  if (connector.availability_status === 'temporarily_unavailable') return true;
  if (connector.capability_manifest?.containment_active === true) return true;
  return isMongoContainedType(connector.id || connector.source_type);
}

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

function formatRelativeFreshness(iso) {
  if (!iso) return 'Never synced';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'Unknown';
  const diffMin = Math.floor((Date.now() - d.getTime()) / 60000);
  if (diffMin < 1) return 'Just now';
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  return `${Math.floor(diffHr / 24)}d ago`;
}

export default function LiveConnectorsHub({
  dataSources = [],
  dbDocuments = [],
  syncingSourceId,
  onSyncSource,
  onVerifySource,
  onDisconnectSource,
  onUpdateSchedule,
  onViewDocuments,
  onStartConnect,
  onLoadRuns,
  onCancelRun,
  onRetryRun,
  onRotateCredentials,
}) {
  const [viewMode, setViewMode] = useState('all'); // 'all' | 'active' | 'catalog'
  const [statusFilter, setStatusFilter] = useState('all'); // 'all' | 'connected' | 'failed'
  const [searchQuery, setSearchQuery] = useState('');
  const [hoveredCardId, setHoveredCardId] = useState(null);
  const [expandedRunsSourceId, setExpandedRunsSourceId] = useState(null);
  const [runsBySource, setRunsBySource] = useState({});
  const [runsLoadingId, setRunsLoadingId] = useState(null);
  const [runsErrorBySource, setRunsErrorBySource] = useState({});
  const [rotatingSourceId, setRotatingSourceId] = useState(null);
  const [verifyingSourceId, setVerifyingSourceId] = useState(null);
  const [catalogById, setCatalogById] = useState({});

  useEffect(() => {
    const token = typeof localStorage !== 'undefined' ? localStorage.getItem('ctl_token') : null;
    if (!token) return undefined;
    const controller = new AbortController();
    const wsId = typeof localStorage !== 'undefined' ? localStorage.getItem('ctl_workspace_id') : null;
    const headers = { Authorization: `Bearer ${token}` };
    if (wsId) headers['X-Workspace-Id'] = wsId;
    fetch('/v1/sources/catalog', { headers, signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data || !Array.isArray(data.connectors)) return;
        const map = {};
        data.connectors.forEach((c) => {
          if (c && c.id) map[String(c.id).toLowerCase()] = c;
        });
        setCatalogById(map);
      })
      .catch(() => {
        // Offline / unit mount fallback keeps local containment rules active.
      });
    return () => controller.abort();
  }, []);

  const handleVerifyClick = async (sourceId, sourceName) => {
    if (!onVerifySource) return;
    setVerifyingSourceId(sourceId);
    try {
      await onVerifySource(sourceId, sourceName);
    } finally {
      setVerifyingSourceId(null);
    }
  };

  const toggleRunHistory = async (sourceId) => {
    if (expandedRunsSourceId === sourceId) {
      setExpandedRunsSourceId(null);
      return;
    }
    setExpandedRunsSourceId(sourceId);
    if (!onLoadRuns) return;
    setRunsLoadingId(sourceId);
    setRunsErrorBySource((prev) => ({ ...prev, [sourceId]: null }));
    try {
      const runs = await onLoadRuns(sourceId);
      setRunsBySource((prev) => ({ ...prev, [sourceId]: Array.isArray(runs) ? runs : [] }));
    } catch (err) {
      setRunsErrorBySource((prev) => ({ ...prev, [sourceId]: err?.message || 'Failed to load run history.' }));
    } finally {
      setRunsLoadingId(null);
    }
  };

  const refreshRunHistory = async (sourceId) => {
    if (!onLoadRuns) return;
    setRunsLoadingId(sourceId);
    setRunsErrorBySource((prev) => ({ ...prev, [sourceId]: null }));
    try {
      const runs = await onLoadRuns(sourceId);
      setRunsBySource((prev) => ({ ...prev, [sourceId]: Array.isArray(runs) ? runs : [] }));
    } catch (err) {
      setRunsErrorBySource((prev) => ({ ...prev, [sourceId]: err?.message || 'Failed to refresh runs.' }));
    } finally {
      setRunsLoadingId(null);
    }
  };

  const handleRotateClick = async (sourceId, sourceName) => {
    if (!onRotateCredentials) return;
    setRotatingSourceId(sourceId);
    try {
      await onRotateCredentials(sourceId, sourceName);
    } finally {
      setRotatingSourceId(null);
    }
  };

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
        (s) => (s.connection_config?.connection_status || '').toLowerCase() === 'connected'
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

  const enrichedCatalog = useMemo(
    () =>
      LIVE_CATALOG.map((item) => {
        const remote = catalogById[item.id.toLowerCase()];
        const contained = remote
          ? isConnectorContained(remote)
          : isMongoContainedType(item.id);
        return {
          ...item,
          availability_status: contained
            ? 'temporarily_unavailable'
            : remote?.availability_status || 'available',
          containment_notice: contained
            ? remote?.containment_notice || MONGODB_CONTAINMENT_NOTICE
            : null,
          capability_manifest: remote?.capability_manifest || {
            live_supported: !contained,
            containment_active: contained,
            containment_reason: contained ? 'egress_unqualified' : null,
          },
          live_supported: contained ? false : remote?.live_supported ?? true,
        };
      }),
    [catalogById]
  );

  const filteredCatalog = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return enrichedCatalog;
    return enrichedCatalog.filter(
      (c) =>
        c.name.toLowerCase().includes(q) ||
        c.category_label.toLowerCase().includes(q) ||
        c.description.toLowerCase().includes(q)
    );
  }, [searchQuery, enrichedCatalog]);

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
                const isContained = isMongoContainedType(src.source_type);
                const isBlocked = rawStatus === 'blocked' || isContained;
                const isPartial = rawStatus === 'partial';
                const isQueued = rawStatus === 'queued';
                const isUnverified = rawStatus === 'unverified' || src.health_status === 'unverified';
                const healthLabel = isContained
                  ? 'Temporarily unavailable'
                  : isBlocked
                    ? 'Blocked'
                    : isFailed
                      ? 'Health error'
                      : isSyncing
                        ? 'Syncing'
                        : isQueued
                          ? 'Queued'
                          : isConnected
                            ? 'Connected'
                            : isUnverified
                              ? 'Unverified'
                              : 'Disconnected';
                const healthColor = isBlocked || isFailed
                  ? '#DC2626'
                  : isSyncing || isQueued
                    ? '#2563EB'
                    : isConnected
                      ? '#059669'
                      : isUnverified
                        ? '#B45309'
                        : '#64748B';
                const healthBg = isBlocked || isFailed
                  ? '#FEF2F2'
                  : isSyncing || isQueued
                    ? '#EFF6FF'
                    : isConnected
                      ? '#ECFDF5'
                      : isUnverified
                        ? '#FFFBEB'
                        : '#F1F5F9';

                const syncStatusLabel = isSyncing
                  ? 'Syncing'
                  : isQueued
                    ? 'Queued'
                    : isPartial
                      ? 'Partial'
                      : isFailed
                        ? 'Sync failed'
                        : src.last_synced_at
                          ? 'Synced'
                          : 'Never synced';
                const syncStatusColor = isSyncing || isQueued
                  ? '#2563EB'
                  : isPartial
                    ? '#B45309'
                    : isFailed
                      ? '#DC2626'
                      : src.last_synced_at
                        ? '#0F766E'
                        : '#64748B';
                const syncStatusBg = isSyncing || isQueued
                  ? '#EFF6FF'
                  : isPartial
                    ? '#FFFBEB'
                    : isFailed
                      ? '#FEF2F2'
                      : src.last_synced_at
                        ? '#F0FDFA'
                        : '#F1F5F9';

                const meta = getProviderMeta(src.source_type);
                const docCount =
                  cfg.discovered_items_count ||
                  dbDocuments.filter((d) => d.source_id === src.id).length;
                const currentSchedule = cfg.schedule || 'off';
                const isHovered = hoveredCardId === src.id;
                const isRunsExpanded = expandedRunsSourceId === src.id;
                const sourceRuns = runsBySource[src.id] || [];
                const runsError = runsErrorBySource[src.id];
                const isRunsLoading = runsLoadingId === src.id;
                const keyId = src.credential_key_id || cfg.credential_key_id;
                const hasCreds = Boolean(src.credentials_configured ?? cfg.credentials_configured);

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
                          <div style={{ marginTop: '3px', display: 'flex', alignItems: 'center', gap: '5px', flexWrap: 'wrap' }}>
                            <span
                              title="Connection health"
                              style={{
                                fontSize: '0.65rem',
                                fontWeight: 600,
                                padding: '1px 7px',
                                borderRadius: '999px',
                                backgroundColor: healthBg,
                                color: healthColor,
                              }}
                            >
                              {healthLabel}
                            </span>
                            <span
                              title="Latest sync status"
                              style={{
                                fontSize: '0.65rem',
                                fontWeight: 600,
                                padding: '1px 7px',
                                borderRadius: '999px',
                                backgroundColor: syncStatusBg,
                                color: syncStatusColor,
                              }}
                            >
                              {syncStatusLabel}
                            </span>
                            <span
                              title="Knowledge freshness"
                              style={{
                                fontSize: '0.65rem',
                                fontWeight: 500,
                                color: '#64748B',
                              }}
                            >
                              · {formatRelativeFreshness(src.last_synced_at)}
                            </span>
                          </div>
                          <div style={{ fontSize: '0.71rem', color: '#64748B', marginTop: '4px' }}>
                            {meta.name} · Authority {src.authority_level}%{keyId ? ` · Key ${keyId}` : ''}
                          </div>
                        </div>
                      </div>

                      <select
                        value={isContained ? 'off' : currentSchedule}
                        onChange={(e) => onUpdateSchedule?.(src.id, e.target.value)}
                        disabled={isContained}
                        title={isContained ? 'Sync paused while provider is temporarily unavailable' : 'Sync schedule'}
                        style={{
                          padding: '4px 8px',
                          fontSize: '0.72rem',
                          fontWeight: 500,
                          borderRadius: '7px',
                          border: '1px solid #E5E7EB',
                          backgroundColor: isContained ? '#F8FAFC' : '#FFFFFF',
                          color: isContained ? '#94A3B8' : '#334155',
                          cursor: isContained ? 'not-allowed' : 'pointer',
                          flexShrink: 0,
                        }}
                      >
                        <option value="off">Manual sync</option>
                        <option value="1m">Every 1m</option>
                        <option value="10m">Every 10m</option>
                      </select>
                    </div>

                    {isContained && (
                      <div
                        data-testid={`source-containment-notice-${src.id}`}
                        role="status"
                        style={{
                          backgroundColor: '#FFFBEB',
                          border: '1px solid #FDE68A',
                          borderRadius: '8px',
                          padding: '8px 10px',
                          fontSize: '0.72rem',
                          color: '#92400E',
                          lineHeight: 1.4,
                        }}
                      >
                        {catalogById[(src.source_type || '').toLowerCase()]?.containment_notice ||
                          MONGODB_CONTAINMENT_NOTICE}
                      </div>
                    )}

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
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                      <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                        {isContained ? (
                          <button
                            type="button"
                            disabled
                            title={MONGODB_CONTAINMENT_NOTICE}
                            style={{
                              padding: '6px 12px',
                              borderRadius: '7px',
                              border: '1px solid #E5E7EB',
                              backgroundColor: '#F1F5F9',
                              color: '#94A3B8',
                              fontSize: '0.74rem',
                              fontWeight: 600,
                              cursor: 'not-allowed',
                            }}
                          >
                            Sync unavailable
                          </button>
                        ) : !isConnected && !isSyncing && !isQueued && onVerifySource ? (
                          <button
                            type="button"
                            onClick={() => handleVerifyClick(src.id, src.name)}
                            disabled={verifyingSourceId === src.id}
                            style={{
                              padding: '6px 12px',
                              borderRadius: '7px',
                              border: verifyingSourceId === src.id ? '1px solid #E5E7EB' : 'none',
                              backgroundColor: verifyingSourceId === src.id ? '#F8FAFC' : '#EA580C',
                              color: verifyingSourceId === src.id ? '#475569' : '#FFFFFF',
                              fontSize: '0.74rem',
                              fontWeight: 600,
                              cursor: verifyingSourceId === src.id ? 'wait' : 'pointer',
                              transition: 'all 0.15s ease',
                            }}
                          >
                            {verifyingSourceId === src.id ? 'Verifying...' : 'Verify & Connect'}
                          </button>
                        ) : (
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
                        )}

                        <button
                          type="button"
                          onClick={() => onViewDocuments?.(src.id)}
                          style={{
                            padding: '6px 10px',
                            borderRadius: '7px',
                            border: '1px solid #E5E7EB',
                            backgroundColor: '#FFFFFF',
                            color: '#1E293B',
                            fontSize: '0.73rem',
                            fontWeight: 600,
                            cursor: 'pointer',
                          }}
                        >
                          Docs ({docCount.toLocaleString()})
                        </button>

                        {onLoadRuns && (
                          <button
                            type="button"
                            onClick={() => toggleRunHistory(src.id)}
                            style={{
                              padding: '6px 10px',
                              borderRadius: '7px',
                              border: `1px solid ${isRunsExpanded ? '#CBD5E1' : '#E5E7EB'}`,
                              backgroundColor: isRunsExpanded ? '#F8FAFC' : '#FFFFFF',
                              color: '#334155',
                              fontSize: '0.73rem',
                              fontWeight: 600,
                              cursor: 'pointer',
                            }}
                          >
                            {isRunsExpanded ? 'Hide runs' : 'Runs'}
                          </button>
                        )}
                      </div>

                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                        {onRotateCredentials && hasCreds && (
                          <button
                            type="button"
                            disabled={rotatingSourceId === src.id}
                            onClick={() => handleRotateClick(src.id, src.name)}
                            style={{
                              border: 'none',
                              background: 'transparent',
                              color: '#475569',
                              fontSize: '0.71rem',
                              fontWeight: 500,
                              cursor: rotatingSourceId === src.id ? 'wait' : 'pointer',
                              padding: '4px 6px',
                            }}
                          >
                            {rotatingSourceId === src.id ? 'Rotating...' : 'Rotate key'}
                          </button>
                        )}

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

                    {isRunsExpanded && (
                      <div
                        style={{
                          marginTop: '2px',
                          padding: '10px',
                          borderRadius: '8px',
                          backgroundColor: '#F8FAFC',
                          border: '1px solid #E2E8F0',
                          display: 'flex',
                          flexDirection: 'column',
                          gap: '8px',
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <span style={{ fontSize: '0.71rem', fontWeight: 700, color: '#0F172A' }}>
                            Durable sync runs
                          </span>
                          <button
                            type="button"
                            onClick={() => refreshRunHistory(src.id)}
                            style={{
                              border: 'none',
                              background: 'transparent',
                              color: '#2563EB',
                              fontSize: '0.69rem',
                              fontWeight: 600,
                              cursor: 'pointer',
                              padding: 0,
                            }}
                          >
                            Refresh
                          </button>
                        </div>

                        {isRunsLoading && (
                          <div style={{ fontSize: '0.71rem', color: '#64748B' }}>Loading run history...</div>
                        )}
                        {runsError && (
                          <div style={{ fontSize: '0.71rem', color: '#DC2626' }}>{runsError}</div>
                        )}
                        {!isRunsLoading && !runsError && sourceRuns.length === 0 && (
                          <div style={{ fontSize: '0.71rem', color: '#64748B' }}>
                            No durable sync runs recorded yet.
                          </div>
                        )}
                        {!isRunsLoading && !runsError && sourceRuns.slice(0, 5).map((run) => {
                          const canCancel = run.status === 'QUEUED' || run.status === 'RUNNING';
                          const canRetry = run.status === 'FAILED' || run.status === 'CANCELLED' || run.status === 'PARTIAL';
                          return (
                            <div
                              key={run.id}
                              style={{
                                backgroundColor: '#FFFFFF',
                                border: '1px solid #E2E8F0',
                                borderRadius: '6px',
                                padding: '7px 9px',
                                display: 'flex',
                                flexDirection: 'column',
                                gap: '3px',
                              }}
                            >
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                                <span style={{ fontSize: '0.7rem', fontWeight: 700, color: run.status === 'FAILED' ? '#DC2626' : run.status === 'SUCCEEDED' ? '#059669' : '#1E293B' }}>
                                  {run.status} · {run.stage || 'PENDING'} (att {run.attempt ?? 1})
                                </span>
                                <div style={{ display: 'flex', gap: '6px' }}>
                                  {canCancel && onCancelRun && (
                                    <button
                                      type="button"
                                      onClick={async () => {
                                        await onCancelRun(src.id, run.id);
                                        await refreshRunHistory(src.id);
                                      }}
                                      style={{ border: '1px solid #FCA5A5', background: '#FEF2F2', color: '#DC2626', borderRadius: '5px', fontSize: '0.66rem', fontWeight: 600, padding: '1px 6px', cursor: 'pointer' }}
                                    >
                                      Cancel
                                    </button>
                                  )}
                                  {canRetry && onRetryRun && (
                                    <button
                                      type="button"
                                      onClick={async () => {
                                        await onRetryRun(src.id, run.id);
                                        await refreshRunHistory(src.id);
                                      }}
                                      style={{ border: '1px solid #CBD5E1', background: '#FFFFFF', color: '#0F172A', borderRadius: '5px', fontSize: '0.66rem', fontWeight: 600, padding: '1px 6px', cursor: 'pointer' }}
                                    >
                                      Retry
                                    </button>
                                  )}
                                </div>
                              </div>
                              <div style={{ fontSize: '0.67rem', color: '#64748B' }}>
                                {run.documents_synced ?? 0} docs · {run.documents_deleted ?? 0} deleted · {run.claims_extracted ?? 0} claims · {run.conflicts_detected ?? 0} conflicts · {run.execution_time_ms ?? 0}ms
                              </div>
                              {run.error_summary && (
                                <div style={{ fontSize: '0.67rem', color: '#B91C1C' }}>
                                  {run.error_summary}
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    )}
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
              const isContained = isConnectorContained(connector);

              return (
                <div
                  key={connector.id}
                  data-testid={`catalog-card-${connector.id}`}
                  onMouseEnter={() => setHoveredCardId(`cat-${connector.id}`)}
                  onMouseLeave={() => setHoveredCardId(null)}
                  style={{
                    backgroundColor: '#FFFFFF',
                    border: `1px solid ${isContained ? '#FDE68A' : isHovered ? '#CBD5E1' : '#E5E7EB'}`,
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

                      {isContained ? (
                        <span
                          data-testid={`catalog-restricted-badge-${connector.id}`}
                          style={{
                            fontSize: '0.67rem',
                            fontWeight: 600,
                            padding: '2px 8px',
                            borderRadius: '999px',
                            backgroundColor: '#FFFBEB',
                            color: '#B45309',
                            border: '1px solid #FDE68A',
                            whiteSpace: 'nowrap',
                          }}
                        >
                          Temporarily unavailable
                        </span>
                      ) : existingCount > 0 ? (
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
                      ) : null}
                    </div>

                    <p style={{ margin: '10px 0 0 0', fontSize: '0.75rem', color: '#475569', lineHeight: 1.45 }}>
                      {connector.description}
                    </p>

                    {isContained && (
                      <div
                        data-testid={`catalog-containment-notice-${connector.id}`}
                        style={{
                          marginTop: '8px',
                          padding: '7px 9px',
                          borderRadius: '7px',
                          backgroundColor: '#FFFBEB',
                          border: '1px solid #FDE68A',
                          fontSize: '0.70rem',
                          color: '#92400E',
                          lineHeight: 1.4,
                        }}
                      >
                        {connector.containment_notice || MONGODB_CONTAINMENT_NOTICE}
                      </div>
                    )}
                  </div>

                  <button
                    type="button"
                    disabled={isContained}
                    onClick={() => {
                      if (isContained) return;
                      onStartConnect?.(connector, existingCount);
                    }}
                    style={{
                      alignSelf: 'flex-start',
                      border: 'none',
                      background: 'transparent',
                      padding: 0,
                      color: isContained ? '#94A3B8' : '#EA580C',
                      fontSize: '0.76rem',
                      fontWeight: 600,
                      cursor: isContained ? 'not-allowed' : 'pointer',
                    }}
                  >
                    {isContained ? 'Unavailable pending qualification' : `Connect ${connector.shortLabel} →`}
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
