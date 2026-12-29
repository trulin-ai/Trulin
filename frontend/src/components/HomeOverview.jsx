import React, { useEffect, useState } from 'react';
import {
  authTransitionGuard,
  buildAuthorizationScope,
  createScopedValue,
  EMPTY_SCOPED_VALUE,
  isProtectedResponseFresh,
  normalizeWorkspaceId,
  readScopedValue,
  sessionLifecycle,
} from '../utils/batchLoader.js';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BarChart3,
  CheckCircle2,
  Clock,
  FileCheck2,
  FileText,
  FolderUp,
  History,
  KeyRound,
  Link2,
  Scale,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Zap,
} from 'lucide-react';

function getGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good Morning';
  if (hour < 17) return 'Good Afternoon';
  return 'Good Evening';
}

function formatRelativeTime(iso) {
  if (!iso) return 'just now';
  const diffMs = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(diffMs) || diffMs < 0) return 'just now';
  const mins = Math.floor(diffMs / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

function MiniSparkline({ color, id }) {
  return (
    <svg width="52" height="24" viewBox="0 0 68 30" fill="none" aria-hidden="true" style={{ flexShrink: 0 }}>
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.22" />
          <stop offset="100%" stopColor={color} stopOpacity="0.0" />
        </linearGradient>
      </defs>
      <path
        d="M2 23 C12 22, 16 14, 26 16 C36 18, 42 8, 52 10 C59 11, 63 6, 66 8 L66 29 L2 29 Z"
        fill={`url(#${id})`}
      />
      <path
        d="M2 23 C12 22, 16 14, 26 16 C36 18, 42 8, 52 10 C59 11, 63 6, 66 8"
        stroke={color}
        strokeWidth="1.75"
        strokeLinecap="round"
        fill="none"
      />
    </svg>
  );
}

function HealthDonut({ percent, label }) {
  const clamped = Math.max(0, Math.min(100, Number(percent) || 0));
  const radius = 36;
  const circumference = 2 * Math.PI * radius;
  const strokeDashoffset = circumference - (clamped / 100) * circumference;

  return (
    <div style={{ position: 'relative', width: '92px', height: '92px', flexShrink: 0 }}>
      <svg width="92" height="92" viewBox="0 0 92 92" style={{ transform: 'rotate(-90deg)' }}>
        <circle
          cx="46"
          cy="46"
          r={radius}
          fill="none"
          stroke="#E5E7EB"
          strokeWidth="8"
        />
        <circle
          cx="46"
          cy="46"
          r={radius}
          fill="none"
          stroke="#10B981"
          strokeWidth="8"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={strokeDashoffset}
          style={{ transition: 'stroke-dashoffset 0.5s ease' }}
        />
      </svg>
      <div
        style={{
          position: 'absolute',
          inset: 0,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          textAlign: 'center',
        }}
      >
        <span style={{ fontSize: '0.98rem', fontWeight: 800, color: '#0F172A', lineHeight: 1.1 }}>
          {clamped}%
        </span>
        <span style={{ fontSize: '0.6rem', color: '#64748B', fontWeight: 500, marginTop: '2px' }}>
          {label}
        </span>
      </div>
    </div>
  );
}

const EMPTY_HOME_STATS = Object.freeze({
  totalClaims: 0,
  approvedClaims: 0,
  reviewQueuedClaims: 0,
  rejectedClaims: 0,
  averageTrustScore: 0,
  documentsCount: 0,
  activeTokens: 0,
  pendingConflicts: [],
  pendingEscalations: [],
  recentTelemetry: [],
  auditSummary: null,
  driftAnalysis: null,
  qualityMetrics: null,
  loading: false,
});

const LOADING_HOME_STATS = Object.freeze({
  ...EMPTY_HOME_STATS,
  loading: true,
});

export default function HomeOverview({
  authUser,
  authToken,
  sessionEpoch = 0,
  activeOrg,
  activeWorkspace,
  health,
  onNavigate,
  onOpenHitlModal,
  onOpenComplianceDossier,
}) {
  // Full authorization-scope state prevents previous org/workspace/user/session values
  // (including /v1/steward/drift decayed_claims) from rendering even on the first commit.
  const [statsState, setStatsState] = useState(EMPTY_SCOPED_VALUE);

  const liveScope = buildAuthorizationScope({
    sessionEpoch: Math.max(sessionLifecycle.getSnapshot().sessionEpoch, sessionEpoch || 0),
    userId: authUser?.id || null,
    orgId: activeOrg?.id || null,
    workspaceId: normalizeWorkspaceId(activeWorkspace?.id),
  });
  const stats = readScopedValue(
    statsState,
    liveScope,
    authToken && activeOrg?.id && normalizeWorkspaceId(activeWorkspace?.id) ? LOADING_HOME_STATS : EMPTY_HOME_STATS,
    { includeWorkspace: true }
  );

  const [rightMode, setRightMode] = useState('auto');

  const rawFirst = (authUser?.full_name || authUser?.name || authUser?.email || 'there').split(/[\s@]/)[0];
  const firstName = rawFirst.charAt(0).toUpperCase() + rawFirst.slice(1).toLowerCase();

  const isHealthy = Boolean(health?.database) || health?.status === 'ok' || health?.status === 'healthy';

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const capturedSessionEpoch = sessionLifecycle.getSnapshot().sessionEpoch;
    const wsId = normalizeWorkspaceId(activeWorkspace?.id);
    const guardSnap = authTransitionGuard.getSnapshot();
    const capturedGuard = {
      epoch: guardSnap.epoch,
      userId: authUser?.id || null,
      orgId: activeOrg?.id || null,
      workspaceId: wsId,
      token: authToken || null,
      signal: controller.signal,
    };
    const capturedScope = buildAuthorizationScope({
      sessionEpoch: capturedSessionEpoch,
      userId: authUser?.id || null,
      orgId: activeOrg?.id || null,
      workspaceId: wsId,
    });

    const isStillFresh = () => {
      if (cancelled || controller.signal.aborted) return false;
      if (sessionLifecycle.getSnapshot().sessionEpoch !== capturedSessionEpoch) return false;
      const curGuard = authTransitionGuard.getSnapshot();
      if (curGuard.token !== null && curGuard.token !== capturedGuard.token) return false;
      if (curGuard.userId !== null && curGuard.userId !== capturedGuard.userId) return false;
      if (curGuard.orgId !== null && curGuard.orgId !== capturedGuard.orgId) return false;
      if (wsId && normalizeWorkspaceId(curGuard.workspaceId) !== null && normalizeWorkspaceId(curGuard.workspaceId) !== wsId) return false;
      const liveWs = normalizeWorkspaceId(typeof window !== 'undefined' ? window.trulinWorkspaceId : undefined);
      if (typeof window !== 'undefined' && window.trulinWorkspaceId !== undefined && liveWs !== wsId) return false;
      return true;
    };

    const unsubGuard = authTransitionGuard.subscribe((nextSnap) => {
      const scopeChanged =
        (nextSnap.token !== null && nextSnap.token !== capturedGuard.token) ||
        (nextSnap.userId !== null && nextSnap.userId !== capturedGuard.userId) ||
        (nextSnap.orgId !== null && nextSnap.orgId !== capturedGuard.orgId) ||
        (wsId && normalizeWorkspaceId(nextSnap.workspaceId) !== null && normalizeWorkspaceId(nextSnap.workspaceId) !== wsId);
      if (scopeChanged) {
        controller.abort();
      }
    });

    async function loadHomeData() {
      if (!authToken || !activeOrg?.id || !wsId) {
        if (!cancelled) {
          setStatsState(createScopedValue(EMPTY_HOME_STATS, capturedScope));
        }
        return;
      }

      const headers = {
        Authorization: `Bearer ${authToken}`,
        'X-Organization-ID': activeOrg.id,
        'X-Workspace-ID': wsId,
      };

      let sawUnauthorized = false;
      const safeFetchJson = async (url) => {
        try {
          const res = await fetch(url, { headers, signal: controller.signal });
          if (!isStillFresh()) return null;
          if (res.status === 401) {
            sawUnauthorized = true;
            return null;
          }
          if (!res.ok) return null;
          const json = await res.json();
          if (!isStillFresh()) return null;
          return json;
        } catch {
          return null;
        }
      };

      const orgQuery = encodeURIComponent(activeOrg.id);
      const [
        claimsSummary,
        docs,
        tokens,
        conflicts,
        escalations,
        telemetry,
        auditSummary,
        driftAnalysis,
        qualityMetrics,
      ] = await Promise.all([
        safeFetchJson(`/v1/claims/lifecycle-summary?organization_id=${orgQuery}`),
        safeFetchJson(`/v1/documents?organization_id=${orgQuery}`),
        safeFetchJson('/v1/mcp/tokens'),
        safeFetchJson('/v1/conflicts/pending'),
        safeFetchJson('/v1/hitl/escalations?status=pending'),
        safeFetchJson('/v1/mcp/telemetry?limit=6'),
        safeFetchJson(`/v1/audit/summary?organization_id=${orgQuery}`),
        safeFetchJson(`/v1/steward/drift?organization_id=${orgQuery}`),
        safeFetchJson(`/v1/monitoring/quality?organization_id=${orgQuery}`),
      ]);

      if (!isStillFresh()) return;

      if (sawUnauthorized) {
        setStatsState(createScopedValue(EMPTY_HOME_STATS, capturedScope));
        return;
      }

      const docsList = Array.isArray(docs) ? docs : docs?.items || [];
      const tokensList = Array.isArray(tokens) ? tokens : tokens?.tokens || [];
      const activeTokenCount = tokensList.filter((t) => !t.revoked && !t.is_revoked).length;
      const conflictsList = Array.isArray(conflicts) ? conflicts : conflicts?.items || [];
      const escalationsList = Array.isArray(escalations) ? escalations : escalations?.items || [];
      const telemetryList = Array.isArray(telemetry) ? telemetry : telemetry?.events || [];

      setStatsState(createScopedValue({
        totalClaims: Number(claimsSummary?.total_claims) || 0,
        approvedClaims: Number(claimsSummary?.approved_claims) || 0,
        reviewQueuedClaims: Number(claimsSummary?.review_queued_claims) || 0,
        rejectedClaims: Number(claimsSummary?.rejected_claims) || 0,
        averageTrustScore: Number(claimsSummary?.average_trust_score) || 0,
        documentsCount: docsList.length,
        activeTokens: activeTokenCount,
        pendingConflicts: conflictsList,
        pendingEscalations: escalationsList,
        recentTelemetry: telemetryList,
        auditSummary: auditSummary || null,
        driftAnalysis: driftAnalysis || null,
        qualityMetrics: qualityMetrics || null,
        loading: false,
      }, capturedScope));
    }

    loadHomeData();
    return () => {
      cancelled = true;
      unsubGuard();
      controller.abort();
    };
  }, [authToken, authUser?.id, sessionEpoch, activeOrg?.id, activeWorkspace?.id]);

  const decayedClaims = stats.driftAnalysis?.decayed_claims || [];
  const decayedCount = Number(stats.driftAnalysis?.decayed_claims_count) || 0;
  const freshnessPct =
    stats.driftAnalysis?.freshness_index_pct != null
      ? Math.round(stats.driftAnalysis.freshness_index_pct)
      : null;

  const attentionCount =
    stats.pendingConflicts.length + stats.pendingEscalations.length + decayedCount;

  const totalDecisions = Number(stats.auditSummary?.total_decisions) || 0;
  const allowCount = Number(stats.auditSummary?.allow_count) || 0;
  const reviewCount = Number(stats.auditSummary?.review_count) || 0;
  const blockCount = Number(stats.auditSummary?.block_count) || 0;
  const clarifyCount = Number(stats.auditSummary?.clarify_count) || 0;
  const allowRatePct =
    totalDecisions > 0 && stats.auditSummary?.allow_rate_pct != null
      ? Number(stats.auditSummary.allow_rate_pct)
      : null;
  const avgLatencyMs =
    totalDecisions > 0 && stats.auditSummary?.avg_latency_ms != null
      ? Math.round(stats.auditSummary.avg_latency_ms)
      : null;

  const citationAccuracyPct =
    stats.qualityMetrics?.citation_accuracy != null
      ? Math.round(stats.qualityMetrics.citation_accuracy * 100)
      : null;

  const overallSafetyPct = allowRatePct ?? citationAccuracyPct ?? null;

  const effectiveRightMode =
    rightMode === 'auto'
      ? stats.documentsCount === 0 && totalDecisions === 0 && stats.recentTelemetry.length === 0
        ? 'quickstart'
        : 'health'
      : rightMode;

  const verdictRows = [
    { label: 'Allow', count: allowCount, color: '#10B981' },
    { label: 'Review', count: reviewCount, color: '#F59E0B' },
    { label: 'Block', count: blockCount, color: '#EF4444' },
    { label: 'Clarify', count: clarifyCount, color: '#8B5CF6' },
  ];

  const attentionItems = [
    ...stats.pendingConflicts.slice(0, 2).map((c, idx) => ({
      key: c.id || `c-${idx}`,
      icon: Scale,
      iconBg: '#FFF7ED',
      iconColor: '#EA580C',
      title: c.description || c.summary || 'Policy claim conflict detected',
      meta: `Conflict • ${formatRelativeTime(c.created_at)}`,
      cta: 'Review →',
      onClick: () => onNavigate?.('context_curator', { curatorSubView: 'conflicts' }),
    })),
    ...stats.pendingEscalations.slice(0, 2).map((e, idx) => ({
      key: e.id || `e-${idx}`,
      icon: ShieldAlert,
      iconBg: '#FEF2F2',
      iconColor: '#DC2626',
      title: e.tool_name || e.reason || 'High-risk agent escalation',
      meta: `Awaiting approval • ${formatRelativeTime(e.created_at)}`,
      cta: 'Decide →',
      onClick: () => onOpenHitlModal?.(),
    })),
    ...decayedClaims.slice(0, 2).map((d, idx) => ({
      key: d.claim_id || `d-${idx}`,
      icon: Clock,
      iconBg: '#FEF3C7',
      iconColor: '#B45309',
      title: d.claim_text || d.document_title || 'Stale policy claim',
      meta: `Drift • ${d.age_days}d old`,
      cta: 'Re-Attest →',
      onClick: () => onNavigate?.('context_curator', { curatorSubView: 'drift' }),
    })),
  ].slice(0, 3);

  return (
    <div
      style={{
        width: '100%',
        boxSizing: 'border-box',
        padding: '6px 10px 22px 10px',
        display: 'flex',
        flexDirection: 'column',
        gap: '12px',
      }}
    >
      {/* ================================================================= */}
      {/* ZONE 1: CLEAN HEADER ROW                                          */}
      {/* ================================================================= */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '12px',
          padding: '2px 2px 4px 2px',
        }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '3px' }}>
          <h1
            style={{
              margin: 0,
              fontSize: '1.3rem',
              fontWeight: 800,
              color: '#0F172A',
              letterSpacing: '-0.02em',
            }}
          >
            {getGreeting()}, {firstName}
          </h1>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', fontSize: '0.75rem', color: '#64748B' }}>
            <span>Here&apos;s your Trulin overview for today</span>
            {activeOrg?.name && (
              <>
                <span style={{ color: '#CBD5E1' }}>•</span>
                <span style={{ color: '#475569', fontWeight: 500 }}>{activeOrg.name}</span>
              </>
            )}
            {freshnessPct !== null && stats.totalClaims > 0 && (
              <>
                <span style={{ color: '#CBD5E1' }}>•</span>
                <span style={{ color: '#047857', fontWeight: 600 }}>Freshness {freshnessPct}%</span>
              </>
            )}
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <button
            type="button"
            onClick={() => onOpenComplianceDossier?.()}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '7px',
              padding: '8px 15px',
              borderRadius: '999px',
              border: '1px solid #E2E8F0',
              backgroundColor: '#FFFFFF',
              color: '#1E293B',
              fontSize: '0.8rem',
              fontWeight: 600,
              cursor: 'pointer',
              boxShadow: '0 1px 2px rgba(15, 23, 42, 0.04)',
            }}
          >
            <FileCheck2 size={14} color="#EA580C" />
            Compliance Dossier
          </button>
          <button
            type="button"
            onClick={() => onNavigate?.('playground')}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '7px',
              padding: '8px 18px',
              borderRadius: '999px',
              border: 'none',
              backgroundColor: '#EA580C',
              color: '#FFFFFF',
              fontSize: '0.8rem',
              fontWeight: 600,
              cursor: 'pointer',
              boxShadow: '0 2px 6px rgba(234, 88, 12, 0.25)',
            }}
          >
            <Sparkles size={14} />
            AI Copilot
            <ArrowRight size={14} />
          </button>
        </div>
      </div>

      {/* ================================================================= */}
      {/* ZONE 2: 4 KPI CARDS WITH SPARKLINES                               */}
      {/* ================================================================= */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))',
          gap: '10px',
        }}
      >
        {[
          {
            title: 'Verified Claims',
            value: stats.loading ? '—' : stats.approvedClaims,
            sub:
              stats.totalClaims === 0
                ? 'Upload a document to extract claims'
                : `${stats.totalClaims} total • ${stats.documentsCount} docs`,
            icon: ShieldCheck,
            iconBg: '#DCFCE7',
            iconColor: '#10B981',
            sparkColor: '#10B981',
            sparkId: 'spark-claims',
            onClick: () => onNavigate?.('visual_lineage'),
          },
          {
            title: 'Needs Review',
            value: stats.loading ? '—' : `${attentionCount} open`,
            sub:
              attentionCount > 0
                ? `${stats.pendingConflicts.length} conflicts • ${stats.pendingEscalations.length} HITL • ${decayedCount} stale`
                : 'All conflicts & drift resolved',
            icon: AlertTriangle,
            iconBg: '#FEF3C7',
            iconColor: '#F59E0B',
            sparkColor: '#F59E0B',
            sparkId: 'spark-review',
            onClick: () => onNavigate?.('context_curator', { curatorSubView: 'conflicts' }),
          },
          {
            title: 'MCP Guardrails',
            value: stats.loading ? '—' : `${stats.activeTokens} active`,
            sub:
              totalDecisions > 0
                ? `${totalDecisions} audited decisions`
                : 'Scoped & rate-limited tokens',
            icon: Zap,
            iconBg: '#EDE9FE',
            iconColor: '#7C3AED',
            sparkColor: '#7C3AED',
            sparkId: 'spark-mcp',
            onClick: () => onNavigate?.('integrations'),
          },
          {
            title: 'Decision Safety',
            value: stats.loading ? '—' : overallSafetyPct !== null ? `${overallSafetyPct}%` : '—',
            sub:
              totalDecisions === 0 && citationAccuracyPct === null
                ? 'No audited decisions yet'
                : avgLatencyMs !== null
                  ? `${avgLatencyMs}ms avg latency • ${blockCount} blocked`
                  : 'Citation & guardrail accuracy',
            icon: BarChart3,
            iconBg: '#D1FAE5',
            iconColor: '#059669',
            onClick: () => onNavigate?.('audit'),
          },
        ].map((card) => {
          const Icon = card.icon;
          return (
            <button
              key={card.title}
              type="button"
              onClick={card.onClick}
              style={{
                textAlign: 'left',
                backgroundColor: '#FFFFFF',
                border: '1px solid #E5E7EB',
                borderRadius: '14px',
                padding: '12px 14px',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '8px',
                boxShadow: '0 1px 3px rgba(15, 23, 42, 0.03)',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'flex-start', gap: '10px', minWidth: 0 }}>
                <span
                  style={{
                    width: '32px',
                    height: '32px',
                    borderRadius: '50%',
                    backgroundColor: card.iconBg,
                    color: card.iconColor,
                    display: 'inline-flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    flexShrink: 0,
                    marginTop: '2px',
                  }}
                >
                  <Icon size={15} />
                </span>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: '0.72rem', fontWeight: 600, color: '#475569' }}>
                    {card.title}
                  </div>
                  <div style={{ fontSize: '1.28rem', fontWeight: 800, color: '#0F172A', lineHeight: 1.2, margin: '1px 0 3px 0' }}>
                    {card.value}
                  </div>
                  <div style={{ fontSize: '0.68rem', color: '#64748B', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {card.sub}
                  </div>
                </div>
              </div>
            </button>
          );
        })}
      </div>

      {/* ================================================================= */}
      {/* ZONE 3: TWO-COLUMN GOVERNANCE CENTER                              */}
      {/* ================================================================= */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(310px, 1fr))',
          gap: '12px',
        }}
      >
        {/* Left Card: Needs Your Attention */}
        <div
          style={{
            backgroundColor: '#FFFFFF',
            border: '1px solid #E5E7EB',
            borderRadius: '14px',
            padding: '18px 20px',
            display: 'flex',
            flexDirection: 'column',
            gap: '14px',
            boxShadow: '0 1px 3px rgba(15, 23, 42, 0.03)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ width: '4px', height: '18px', borderRadius: '4px', backgroundColor: '#EA580C', display: 'inline-block' }} />
              <h2 style={{ margin: 0, fontSize: '0.98rem', fontWeight: 700, color: '#0F172A' }}>
                Needs Your Attention
              </h2>
            </div>
            <button
              type="button"
              onClick={() => onNavigate?.('context_curator', { curatorSubView: 'conflicts' })}
              style={{
                border: 'none',
                background: 'none',
                padding: 0,
                color: '#EA580C',
                fontSize: '0.78rem',
                fontWeight: 600,
                cursor: 'pointer',
              }}
            >
              View All →
            </button>
          </div>

          {attentionItems.length === 0 ? (
            <div
              style={{
                padding: '28px 16px',
                borderRadius: '10px',
                backgroundColor: '#F9FAFB',
                border: '1px dashed #E5E7EB',
                textAlign: 'center',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: '6px',
              }}
            >
              <CheckCircle2 size={24} color="#10B981" />
              <div style={{ fontSize: '0.88rem', fontWeight: 600, color: '#1E293B' }}>
                Zero open conflicts, escalations, or stale claims
              </div>
              <div style={{ fontSize: '0.76rem', color: '#64748B' }}>
                {stats.documentsCount === 0
                  ? 'Upload a document to begin conflict, approval, and drift monitoring.'
                  : 'Policy contradictions, high-risk tool approvals, and drifted claims appear here.'}
              </div>
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              {attentionItems.map((item) => {
                const Icon = item.icon;
                return (
                  <div
                    key={item.key}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: '12px',
                      padding: '11px 14px',
                      borderRadius: '11px',
                      backgroundColor: '#F9FAFB',
                      border: '1px solid #F1F5F9',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '12px', minWidth: 0 }}>
                      <span
                        style={{
                          width: '34px',
                          height: '34px',
                          borderRadius: '9px',
                          backgroundColor: item.iconBg,
                          color: item.iconColor,
                          display: 'inline-flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          flexShrink: 0,
                        }}
                      >
                        <Icon size={16} />
                      </span>
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: '0.83rem', fontWeight: 600, color: '#0F172A', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                          {item.title}
                        </div>
                        <div style={{ fontSize: '0.73rem', color: '#64748B', marginTop: '1px' }}>
                          {item.meta}
                        </div>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={item.onClick}
                      style={{
                        flexShrink: 0,
                        padding: '7px 14px',
                        borderRadius: '8px',
                        border: 'none',
                        backgroundColor: '#EA580C',
                        color: '#FFFFFF',
                        fontSize: '0.75rem',
                        fontWeight: 600,
                        cursor: 'pointer',
                      }}
                    >
                      {item.cta}
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Right Card: Guardrail & Knowledge Health */}
        <div
          style={{
            backgroundColor: '#FFFFFF',
            border: '1px solid #E5E7EB',
            borderRadius: '14px',
            padding: '18px 20px',
            display: 'flex',
            flexDirection: 'column',
            gap: '14px',
            boxShadow: '0 1px 3px rgba(15, 23, 42, 0.03)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Activity size={17} color="#7C3AED" />
              <h2 style={{ margin: 0, fontSize: '0.98rem', fontWeight: 700, color: '#0F172A' }}>
                {effectiveRightMode === 'quickstart' ? 'Get Started with Trulin' : 'Guardrail & Knowledge Health'}
              </h2>
            </div>

            <div
              style={{
                display: 'inline-flex',
                backgroundColor: '#F3F4F6',
                borderRadius: '8px',
                padding: '2px',
              }}
            >
              <button
                type="button"
                onClick={() => setRightMode('health')}
                style={{
                  border: 'none',
                  borderRadius: '6px',
                  padding: '4px 10px',
                  fontSize: '0.72rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                  backgroundColor: effectiveRightMode === 'health' ? '#FFF7ED' : 'transparent',
                  color: effectiveRightMode === 'health' ? '#EA580C' : '#64748B',
                }}
              >
                Health
              </button>
              <button
                type="button"
                onClick={() => setRightMode('quickstart')}
                style={{
                  border: 'none',
                  borderRadius: '6px',
                  padding: '4px 10px',
                  fontSize: '0.72rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                  backgroundColor: effectiveRightMode === 'quickstart' ? '#FFF7ED' : 'transparent',
                  color: effectiveRightMode === 'quickstart' ? '#EA580C' : '#64748B',
                }}
              >
                Quickstart
              </button>
            </div>
          </div>

          {effectiveRightMode === 'quickstart' ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))',
                  gap: '10px',
                }}
              >
                {[
                  {
                    icon: FileText,
                    title: 'Verified Knowledge',
                    desc: 'Extract structured claims from PDFs & connectors with citations.',
                  },
                  {
                    icon: Scale,
                    title: 'Conflict & Drift Detection',
                    desc: 'Catch contradicting policies before agents act on stale rules.',
                  },
                  {
                    icon: ShieldCheck,
                    title: 'MCP Guardrail Gate',
                    desc: 'Enforce role ceilings, signed permits, and human approvals.',
                  },
                  {
                    icon: History,
                    title: 'Tamper-Evident Audit',
                    desc: 'Trace every query, claim lineage, and agent decision.',
                  },
                ].map((item) => {
                  const Icon = item.icon;
                  return (
                    <div
                      key={item.title}
                      style={{
                        padding: '10px 12px',
                        borderRadius: '10px',
                        backgroundColor: '#F9FAFB',
                        border: '1px solid #F1F5F9',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '4px',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.78rem', fontWeight: 700, color: '#1E293B' }}>
                        <Icon size={14} color="#EA580C" />
                        {item.title}
                      </div>
                      <div style={{ fontSize: '0.72rem', color: '#64748B', lineHeight: 1.4 }}>
                        {item.desc}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
                <button
                  type="button"
                  onClick={() => onNavigate?.('ingestion', { docView: 'folders' })}
                  style={{
                    padding: '8px 14px',
                    borderRadius: '8px',
                    border: 'none',
                    backgroundColor: '#EA580C',
                    color: '#FFFFFF',
                    fontSize: '0.78rem',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  Upload First Document
                </button>
                <button
                  type="button"
                  onClick={() => onNavigate?.('integrations', { mcpSubView: 'configs' })}
                  style={{
                    padding: '8px 14px',
                    borderRadius: '8px',
                    border: '1px solid #CBD5E1',
                    backgroundColor: '#FFFFFF',
                    color: '#1E293B',
                    fontSize: '0.78rem',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  Connect MCP Client
                </button>
              </div>
            </div>
          ) : (
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '18px',
                flexWrap: 'wrap',
                paddingTop: '4px',
              }}
            >
              {/* Left: Donut Ring */}
              <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '6px' }}>
                <HealthDonut percent={overallSafetyPct} label="Safety Rate" />
                <span style={{ fontSize: '0.72rem', color: '#64748B', fontWeight: 500 }}>
                  {totalDecisions} audited {totalDecisions === 1 ? 'decision' : 'decisions'}
                </span>
              </div>

              {/* Middle: Verdict Breakdown Table */}
              <div style={{ flex: 1, minWidth: '165px', display: 'flex', flexDirection: 'column', gap: '9px' }}>
                {verdictRows.map((row) => {
                  const pct =
                    totalDecisions > 0 ? `${((row.count / totalDecisions) * 100).toFixed(1)}%` : '0%';
                  return (
                    <div
                      key={row.label}
                      style={{
                        display: 'grid',
                        gridTemplateColumns: '1fr auto auto',
                        alignItems: 'center',
                        gap: '14px',
                        fontSize: '0.78rem',
                      }}
                    >
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '7px', color: '#475569', fontWeight: 500 }}>
                        <span style={{ width: '8px', height: '8px', borderRadius: '50%', backgroundColor: row.color }} />
                        {row.label}
                      </span>
                      <strong style={{ color: '#0F172A', textAlign: 'right' }}>{row.count}</strong>
                      <span style={{ color: '#64748B', width: '40px', textAlign: 'right' }}>{pct}</span>
                    </div>
                  );
                })}
              </div>

              {/* Right: System Status Card */}
              <div
                style={{
                  minWidth: '132px',
                  padding: '18px 16px',
                  borderRadius: '12px',
                  backgroundColor: isHealthy && attentionCount === 0 ? '#ECFDF5' : '#FFFBEB',
                  border: `1px solid ${isHealthy && attentionCount === 0 ? '#D1FAE5' : '#FDE68A'}`,
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  justifyContent: 'center',
                  textAlign: 'center',
                  gap: '6px',
                }}
              >
                <span
                  style={{
                    width: '32px',
                    height: '32px',
                    borderRadius: '50%',
                    backgroundColor: isHealthy && attentionCount === 0 ? '#10B981' : '#F59E0B',
                    color: '#FFFFFF',
                    display: 'inline-flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                  }}
                >
                  {isHealthy && attentionCount === 0 ? <CheckCircle2 size={17} /> : <AlertTriangle size={17} />}
                </span>
                <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0F172A', lineHeight: 1.25 }}>
                  {!isHealthy
                    ? 'Checking System'
                    : attentionCount === 0
                      ? 'All Systems Healthy'
                      : `${attentionCount} Open ${attentionCount === 1 ? 'Item' : 'Items'}`}
                </div>
                <div style={{ fontSize: '0.7rem', color: '#64748B' }}>
                  {!isHealthy
                    ? 'Verifying DB...'
                    : attentionCount === 0
                      ? 'No active issues'
                      : 'Review in queue'}
                </div>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* ================================================================= */}
      {/* ZONE 4: QUICK ACTIONS DOCK                                        */}
      {/* ================================================================= */}
      <div
        style={{
          backgroundColor: '#FFFFFF',
          border: '1px solid #E5E7EB',
          borderRadius: '14px',
          padding: '16px 18px',
          display: 'flex',
          flexDirection: 'column',
          gap: '12px',
          boxShadow: '0 1px 3px rgba(15, 23, 42, 0.03)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '7px', fontSize: '0.88rem', fontWeight: 700, color: '#0F172A' }}>
            <Zap size={15} color="#EA580C" />
            Quick Actions
          </div>
          <button
            type="button"
            onClick={() => onNavigate?.('integrations')}
            style={{
              border: 'none',
              background: 'none',
              padding: 0,
              color: '#EA580C',
              fontSize: '0.78rem',
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            Explore More →
          </button>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(145px, 1fr))',
            gap: '8px',
          }}
        >
          {[
            {
              label: 'Upload Document',
              icon: FolderUp,
              bg: '#EFF6FF',
              color: '#2563EB',
              onClick: () => onNavigate?.('ingestion', { docView: 'folders' }),
            },
            {
              label: 'Connect Source',
              icon: Link2,
              bg: '#F5F3FF',
              color: '#7C3AED',
              onClick: () => onNavigate?.('ingestion', { docView: 'connectors' }),
            },
            {
              label: 'Create MCP Token',
              icon: KeyRound,
              bg: '#FFF7ED',
              color: '#EA580C',
              onClick: () => onNavigate?.('integrations', { mcpSubView: 'configs' }),
            },
            {
              label: 'Export Compliance Dossier',
              icon: FileCheck2,
              bg: '#ECFDF5',
              color: '#059669',
              onClick: () => onOpenComplianceDossier?.(),
            },
            {
              label: 'View Audit Log',
              icon: History,
              bg: '#EEF2FF',
              color: '#4F46E5',
              onClick: () => onNavigate?.('audit'),
            },
          ].map((action) => {
            const Icon = action.icon;
            return (
              <button
                key={action.label}
                type="button"
                onClick={action.onClick}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '10px',
                  padding: '10px 12px',
                  borderRadius: '9px',
                  border: '1px solid #F1F5F9',
                  backgroundColor: action.bg,
                  color: '#0F172A',
                  fontSize: '0.74rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                  textAlign: 'left',
                }}
              >
                <Icon size={16} color={action.color} style={{ flexShrink: 0 }} />
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {action.label}
                </span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
