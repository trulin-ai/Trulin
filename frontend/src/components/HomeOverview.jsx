import React, { useEffect, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Bot,
  CheckCircle2,
  Database,
  FileText,
  FolderUp,
  History,
  KeyRound,
  Link2,
  Scale,
  ShieldCheck,
  Sparkles,
  Zap,
} from 'lucide-react';

function getGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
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

export default function HomeOverview({
  authUser,
  authToken,
  activeOrg,
  activeWorkspace,
  health,
  onNavigate,
  onOpenHitlModal,
}) {
  const [askText, setAskText] = useState('');
  const [askLoading, setAskLoading] = useState(false);
  const [askResult, setAskResult] = useState(null);
  const [askError, setAskError] = useState('');

  const [stats, setStats] = useState({
    verifiedClaims: 0,
    documentsCount: 0,
    activeTokens: 0,
    pendingConflicts: [],
    pendingEscalations: [],
    recentTelemetry: [],
    loading: true,
  });

  // Right-panel mode: 'activity' | 'quickstart' (auto-selects quickstart when 0 docs)
  const [rightMode, setRightMode] = useState('auto');

  const firstName =
    (authUser?.full_name || authUser?.name || authUser?.email || 'there')
      .split(/[\s@]/)[0];

  const isHealthy = Boolean(health?.database) || health?.status === 'ok' || health?.status === 'healthy';

  useEffect(() => {
    let cancelled = false;

    async function loadHomeData() {
      if (!authToken || !activeOrg?.id) {
        if (!cancelled) {
          setStats((prev) => ({ ...prev, loading: false }));
        }
        return;
      }

      const headers = {
        Authorization: `Bearer ${authToken}`,
        'X-Organization-ID': activeOrg.id,
      };
      if (activeWorkspace?.id) {
        headers['X-Workspace-ID'] = activeWorkspace.id;
      }

      const safeFetchJson = async (url) => {
        try {
          const res = await fetch(url, { headers });
          if (!res.ok) return null;
          return await res.json();
        } catch {
          return null;
        }
      };

      const [claimsSummary, docs, tokens, conflicts, escalations, telemetry] = await Promise.all([
        safeFetchJson('/v1/claims/lifecycle-summary'),
        safeFetchJson('/v1/documents'),
        safeFetchJson('/v1/mcp/tokens'),
        safeFetchJson('/v1/conflicts/pending'),
        safeFetchJson('/v1/hitl/escalations?status=pending'),
        safeFetchJson('/v1/mcp/telemetry?limit=6'),
      ]);

      if (cancelled) return;

      const verifiedCount =
        claimsSummary?.verified ??
        claimsSummary?.by_status?.verified ??
        claimsSummary?.total ??
        0;

      const docsList = Array.isArray(docs) ? docs : docs?.items || [];
      const tokensList = Array.isArray(tokens) ? tokens : tokens?.tokens || [];
      const activeTokenCount = tokensList.filter((t) => !t.revoked && !t.is_revoked).length;
      const conflictsList = Array.isArray(conflicts) ? conflicts : conflicts?.items || [];
      const escalationsList = Array.isArray(escalations) ? escalations : escalations?.items || [];
      const telemetryList = Array.isArray(telemetry) ? telemetry : telemetry?.events || [];

      setStats({
        verifiedClaims: Number(verifiedCount) || 0,
        documentsCount: docsList.length,
        activeTokens: activeTokenCount,
        pendingConflicts: conflictsList,
        pendingEscalations: escalationsList,
        recentTelemetry: telemetryList,
        loading: false,
      });
    }

    loadHomeData();
    return () => {
      cancelled = true;
    };
  }, [authToken, activeOrg?.id, activeWorkspace?.id]);

  const handleQuickAsk = async (promptOverride) => {
    const query = (promptOverride ?? askText).trim();
    if (!query) {
      onNavigate?.('playground');
      return;
    }
    if (!authToken || !activeOrg?.id) {
      onNavigate?.('playground');
      return;
    }

    setAskText(query);
    setAskLoading(true);
    setAskError('');
    setAskResult(null);

    try {
      const headers = {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${authToken}`,
        'X-Organization-ID': activeOrg.id,
      };
      if (activeWorkspace?.id) {
        headers['X-Workspace-ID'] = activeWorkspace.id;
      }
      const res = await fetch('/v1/context/query', {
        method: 'POST',
        headers,
        body: JSON.stringify({
          query,
          workspace_id: activeWorkspace?.id || undefined,
        }),
      });
      if (!res.ok) {
        throw new Error(`Query failed (${res.status})`);
      }
      const data = await res.json();
      setAskResult(data);
    } catch (err) {
      setAskError(err.message || 'Unable to run quick check right now.');
    } finally {
      setAskLoading(false);
    }
  };

  const attentionCount = stats.pendingConflicts.length + stats.pendingEscalations.length;
  const effectiveRightMode =
    rightMode === 'auto'
      ? stats.documentsCount === 0 && stats.recentTelemetry.length === 0
        ? 'quickstart'
        : 'activity'
      : rightMode;

  const quickPrompts = [
    'Check refund ceiling policy',
    'Find active policy conflicts',
    'Summarize verified rules',
  ];

  return (
    <div
      style={{
        maxWidth: '1240px',
        margin: '0 auto',
        padding: '20px 24px 36px 24px',
        display: 'flex',
        flexDirection: 'column',
        gap: '18px',
      }}
    >
      {/* ================================================================= */}
      {/* ZONE 1: HERO BRIEFING & INTERACTIVE TRUST ASK BAR                 */}
      {/* ================================================================= */}
      <div
        style={{
          background: 'linear-gradient(135deg, #FFFDF9 0%, #FFF7ED 55%, #FFEDD5 100%)',
          border: '1px solid #F3E4D3',
          borderRadius: '16px',
          padding: '22px 24px',
          display: 'flex',
          flexDirection: 'column',
          gap: '14px',
          boxShadow: '0 2px 12px rgba(234, 88, 12, 0.04)',
        }}
      >
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: '12px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
            <h1
              style={{
                margin: 0,
                fontSize: '1.5rem',
                fontWeight: 800,
                color: '#1E293B',
                letterSpacing: '-0.02em',
              }}
            >
              {getGreeting()}, {firstName}
            </h1>

            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '6px',
                padding: '4px 10px',
                borderRadius: '999px',
                fontSize: '0.75rem',
                fontWeight: 600,
                backgroundColor: isHealthy ? '#ECFDF5' : '#FEF3C7',
                color: isHealthy ? '#047857' : '#B45309',
                border: `1px solid ${isHealthy ? '#A7F3D0' : '#FDE68A'}`,
              }}
            >
              <span
                style={{
                  width: '7px',
                  height: '7px',
                  borderRadius: '50%',
                  backgroundColor: isHealthy ? '#10B981' : '#F59E0B',
                }}
              />
              {isHealthy ? 'System Healthy' : 'Checking API'}
            </span>

            {activeOrg?.name && (
              <span
                style={{
                  fontSize: '0.75rem',
                  fontWeight: 600,
                  color: '#64748B',
                  backgroundColor: 'rgba(255,255,255,0.75)',
                  padding: '4px 10px',
                  borderRadius: '999px',
                  border: '1px solid #E2E8F0',
                }}
              >
                {activeOrg.name}
              </span>
            )}
          </div>

          <button
            onClick={() => onNavigate?.('playground')}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              padding: '7px 14px',
              borderRadius: '9px',
              border: '1px solid #FED7AA',
              backgroundColor: '#FFFFFF',
              color: '#C2410C',
              fontSize: '0.8rem',
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            <Sparkles size={14} />
            Open AI Copilot
          </button>
        </div>

        <p style={{ margin: 0, fontSize: '0.88rem', color: '#475569' }}>
          Ask a question against verified workspace knowledge, or verify an agent policy before execution.
        </p>

        {/* Interactive Ask Bar */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleQuickAsk();
          }}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            backgroundColor: '#FFFFFF',
            border: '1px solid #E2E8F0',
            borderRadius: '12px',
            padding: '6px 6px 6px 14px',
            boxShadow: '0 1px 4px rgba(15, 23, 42, 0.04)',
          }}
        >
          <Sparkles size={17} color="#EA580C" style={{ flexShrink: 0 }} />
          <input
            type="text"
            value={askText}
            onChange={(e) => setAskText(e.target.value)}
            placeholder="Ask Trulin anything or verify an agent policy..."
            style={{
              flex: 1,
              border: 'none',
              outline: 'none',
              fontSize: '0.9rem',
              color: '#0F172A',
              backgroundColor: 'transparent',
            }}
          />
          <button
            type="submit"
            disabled={askLoading}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              padding: '9px 18px',
              borderRadius: '8px',
              border: 'none',
              backgroundColor: '#EA580C',
              color: '#FFFFFF',
              fontSize: '0.85rem',
              fontWeight: 600,
              cursor: askLoading ? 'wait' : 'pointer',
              opacity: askLoading ? 0.75 : 1,
            }}
          >
            {askLoading ? 'Checking...' : 'Ask'}
            <ArrowRight size={15} />
          </button>
        </form>

        {/* Starter Chips */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          {quickPrompts.map((chip) => (
            <button
              key={chip}
              type="button"
              onClick={() => handleQuickAsk(chip)}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                padding: '5px 11px',
                borderRadius: '999px',
                border: '1px solid #E2E8F0',
                backgroundColor: '#FFFFFF',
                color: '#475569',
                fontSize: '0.75rem',
                fontWeight: 500,
                cursor: 'pointer',
              }}
            >
              <Zap size={12} color="#EA580C" />
              {chip}
            </button>
          ))}
        </div>

        {/* Inline Live Answer Preview */}
        {(askResult || askError) && (
          <div
            style={{
              backgroundColor: '#FFFFFF',
              border: `1px solid ${askError ? '#FECACA' : '#FED7AA'}`,
              borderRadius: '10px',
              padding: '12px 16px',
              display: 'flex',
              flexDirection: 'column',
              gap: '8px',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span
                style={{
                  fontSize: '0.75rem',
                  fontWeight: 700,
                  color: askError ? '#DC2626' : '#C2410C',
                  textTransform: 'uppercase',
                  letterSpacing: '0.04em',
                }}
              >
                {askError ? 'Quick Check Notice' : 'Verified Context Preview'}
              </span>
              <button
                type="button"
                onClick={() => {
                  setAskResult(null);
                  setAskError('');
                }}
                style={{
                  border: 'none',
                  background: 'none',
                  color: '#64748B',
                  fontSize: '0.75rem',
                  cursor: 'pointer',
                }}
              >
                Dismiss
              </button>
            </div>
            <p style={{ margin: 0, fontSize: '0.85rem', color: '#1E293B', lineHeight: 1.5 }}>
              {askError
                ? askError
                : askResult?.answer ||
                  askResult?.summary ||
                  (askResult?.abstained
                    ? 'Abstained: insufficient verified claims in this workspace to answer safely.'
                    : 'Query completed. Open AI Copilot for full claim citations.')}
            </p>
            <div>
              <button
                type="button"
                onClick={() => onNavigate?.('playground')}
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
                Continue in AI Copilot →
              </button>
            </div>
          </div>
        )}
      </div>

      {/* ================================================================= */}
      {/* ZONE 2: 4 LIVE WORKSPACE PULSE KPI CARDS                          */}
      {/* ================================================================= */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
          gap: '14px',
        }}
      >
        {/* Card 1: Verified Claims */}
        <button
          type="button"
          onClick={() => onNavigate?.('visual_lineage')}
          style={{
            textAlign: 'left',
            backgroundColor: '#FFFFFF',
            border: '1px solid #EAE5DD',
            borderRadius: '14px',
            padding: '16px 18px',
            cursor: 'pointer',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', fontSize: '0.8rem', fontWeight: 600, color: '#475569' }}>
              <span style={{ padding: '6px', borderRadius: '8px', backgroundColor: '#FFF7ED', color: '#EA580C', display: 'inline-flex' }}>
                <FileText size={16} />
              </span>
              Verified Claims
            </span>
            <ArrowRight size={15} color="#94A3B8" />
          </div>
          <div style={{ fontSize: '1.65rem', fontWeight: 800, color: '#0F172A' }}>
            {stats.loading ? '—' : stats.verifiedClaims}
          </div>
          <div style={{ fontSize: '0.75rem', color: '#64748B' }}>
            {stats.verifiedClaims === 0 ? 'Upload a document to extract claims' : 'Backed by source citations'}
          </div>
        </button>

        {/* Card 2: Needs Review */}
        <button
          type="button"
          onClick={() => onNavigate?.('context_curator', { curatorSubView: 'conflicts' })}
          style={{
            textAlign: 'left',
            backgroundColor: attentionCount > 0 ? '#FFFBEB' : '#FFFFFF',
            border: `1px solid ${attentionCount > 0 ? '#FDE68A' : '#EAE5DD'}`,
            borderRadius: '14px',
            padding: '16px 18px',
            cursor: 'pointer',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', fontSize: '0.8rem', fontWeight: 600, color: '#475569' }}>
              <span
                style={{
                  padding: '6px',
                  borderRadius: '8px',
                  backgroundColor: attentionCount > 0 ? '#FEF3C7' : '#F1F5F9',
                  color: attentionCount > 0 ? '#D97706' : '#64748B',
                  display: 'inline-flex',
                }}
              >
                <AlertTriangle size={16} />
              </span>
              Needs Review
            </span>
            <ArrowRight size={15} color="#94A3B8" />
          </div>
          <div style={{ fontSize: '1.65rem', fontWeight: 800, color: attentionCount > 0 ? '#B45309' : '#0F172A' }}>
            {stats.loading ? '—' : `${attentionCount} open`}
          </div>
          <div style={{ fontSize: '0.75rem', color: '#64748B' }}>
            {attentionCount > 0 ? 'Conflicts & agent escalations' : 'All conflicts resolved'}
          </div>
        </button>

        {/* Card 3: MCP Agents */}
        <button
          type="button"
          onClick={() => onNavigate?.('integrations')}
          style={{
            textAlign: 'left',
            backgroundColor: '#FFFFFF',
            border: '1px solid #EAE5DD',
            borderRadius: '14px',
            padding: '16px 18px',
            cursor: 'pointer',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', fontSize: '0.8rem', fontWeight: 600, color: '#475569' }}>
              <span style={{ padding: '6px', borderRadius: '8px', backgroundColor: '#EEF2FF', color: '#4F46E5', display: 'inline-flex' }}>
                <Bot size={16} />
              </span>
              MCP Agents
            </span>
            <ArrowRight size={15} color="#94A3B8" />
          </div>
          <div style={{ fontSize: '1.65rem', fontWeight: 800, color: '#0F172A' }}>
            {stats.loading ? '—' : `${stats.activeTokens} active`}
          </div>
          <div style={{ fontSize: '0.75rem', color: '#64748B' }}>
            {stats.activeTokens === 0 ? 'Create a scoped agent token' : 'Scoped & rate-limited'}
          </div>
        </button>

        {/* Card 4: Sources & Ingestion */}
        <button
          type="button"
          onClick={() => onNavigate?.('ingestion', { docView: 'folders' })}
          style={{
            textAlign: 'left',
            backgroundColor: '#FFFFFF',
            border: '1px solid #EAE5DD',
            borderRadius: '14px',
            padding: '16px 18px',
            cursor: 'pointer',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', fontSize: '0.8rem', fontWeight: 600, color: '#475569' }}>
              <span style={{ padding: '6px', borderRadius: '8px', backgroundColor: '#EFF6FF', color: '#2563EB', display: 'inline-flex' }}>
                <Database size={16} />
              </span>
              Sources & Docs
            </span>
            <ArrowRight size={15} color="#94A3B8" />
          </div>
          <div style={{ fontSize: '1.65rem', fontWeight: 800, color: '#0F172A' }}>
            {stats.loading ? '—' : `${stats.documentsCount} docs`}
          </div>
          <div style={{ fontSize: '0.75rem', color: '#64748B' }}>
            {stats.documentsCount === 0 ? 'Ready for PDF, DOCX, or sync' : 'Indexed in Knowledge Vault'}
          </div>
        </button>
      </div>

      {/* ================================================================= */}
      {/* ZONE 3: TWO-COLUMN ACTION CENTER                                  */}
      {/* ================================================================= */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))',
          gap: '16px',
        }}
      >
        {/* Left Card: Needs Your Attention */}
        <div
          style={{
            backgroundColor: '#FFFFFF',
            border: '1px solid #EAE5DD',
            borderRadius: '14px',
            padding: '18px 20px',
            display: 'flex',
            flexDirection: 'column',
            gap: '14px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <AlertTriangle size={17} color={attentionCount > 0 ? '#EA580C' : '#10B981'} />
              <h2 style={{ margin: 0, fontSize: '1rem', fontWeight: 700, color: '#0F172A' }}>
                Needs Your Attention
              </h2>
            </div>
            <span
              style={{
                fontSize: '0.73rem',
                fontWeight: 600,
                padding: '3px 9px',
                borderRadius: '999px',
                backgroundColor: attentionCount > 0 ? '#FFF7ED' : '#ECFDF5',
                color: attentionCount > 0 ? '#C2410C' : '#047857',
              }}
            >
              {attentionCount > 0 ? `${attentionCount} pending` : 'All clear'}
            </span>
          </div>

          {attentionCount === 0 ? (
            <div
              style={{
                padding: '22px 16px',
                borderRadius: '10px',
                backgroundColor: '#FAF8F5',
                border: '1px dashed #E2DDD5',
                textAlign: 'center',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: '6px',
              }}
            >
              <CheckCircle2 size={22} color="#10B981" />
              <div style={{ fontSize: '0.88rem', fontWeight: 600, color: '#1E293B' }}>
                Zero open conflicts or pending escalations
              </div>
              <div style={{ fontSize: '0.78rem', color: '#64748B' }}>
                New policy contradictions or high-risk MCP tool approvals will appear here.
              </div>
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              {stats.pendingConflicts.slice(0, 3).map((conflict, idx) => (
                <div
                  key={conflict.id || idx}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: '12px',
                    padding: '11px 12px',
                    borderRadius: '10px',
                    backgroundColor: '#FAF8F5',
                    border: '1px solid #EFECE6',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                    <span style={{ padding: '7px', borderRadius: '8px', backgroundColor: '#FFF7ED', color: '#EA580C', display: 'inline-flex' }}>
                      <Scale size={15} />
                    </span>
                    <div style={{ minWidth: 0 }}>
                      <div
                        style={{
                          fontSize: '0.84rem',
                          fontWeight: 600,
                          color: '#0F172A',
                          whiteSpace: 'nowrap',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                        }}
                      >
                        {conflict.description || conflict.summary || 'Policy claim conflict detected'}
                      </div>
                      <div style={{ fontSize: '0.74rem', color: '#64748B' }}>
                        Conflict • {formatRelativeTime(conflict.created_at)}
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => onNavigate?.('context_curator', { curatorSubView: 'conflicts' })}
                    style={{
                      flexShrink: 0,
                      padding: '6px 12px',
                      borderRadius: '8px',
                      border: 'none',
                      backgroundColor: '#EA580C',
                      color: '#FFFFFF',
                      fontSize: '0.76rem',
                      fontWeight: 600,
                      cursor: 'pointer',
                    }}
                  >
                    Review →
                  </button>
                </div>
              ))}

              {stats.pendingEscalations.slice(0, 2).map((esc, idx) => (
                <div
                  key={esc.id || idx}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: '12px',
                    padding: '11px 12px',
                    borderRadius: '10px',
                    backgroundColor: '#FAF8F5',
                    border: '1px solid #EFECE6',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                    <span style={{ padding: '7px', borderRadius: '8px', backgroundColor: '#FEF2F2', color: '#DC2626', display: 'inline-flex' }}>
                      <ShieldCheck size={15} />
                    </span>
                    <div style={{ minWidth: 0 }}>
                      <div
                        style={{
                          fontSize: '0.84rem',
                          fontWeight: 600,
                          color: '#0F172A',
                          whiteSpace: 'nowrap',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                        }}
                      >
                        {esc.tool_name || esc.reason || 'High-risk agent escalation'}
                      </div>
                      <div style={{ fontSize: '0.74rem', color: '#64748B' }}>
                        Awaiting human approval • {formatRelativeTime(esc.created_at)}
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => onOpenHitlModal?.()}
                    style={{
                      flexShrink: 0,
                      padding: '6px 12px',
                      borderRadius: '8px',
                      border: 'none',
                      backgroundColor: '#EA580C',
                      color: '#FFFFFF',
                      fontSize: '0.76rem',
                      fontWeight: 600,
                      cursor: 'pointer',
                    }}
                  >
                    Decide →
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Right Card: Adaptive (BrowserStack-style Quickstart OR Live MCP Activity) */}
        <div
          style={{
            backgroundColor: '#FFFFFF',
            border: '1px solid #EAE5DD',
            borderRadius: '14px',
            padding: '18px 20px',
            display: 'flex',
            flexDirection: 'column',
            gap: '14px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Activity size={17} color="#EA580C" />
              <h2 style={{ margin: 0, fontSize: '1rem', fontWeight: 700, color: '#0F172A' }}>
                {effectiveRightMode === 'quickstart' ? 'Get Started with Trulin' : 'Recent MCP & Trust Activity'}
              </h2>
            </div>

            <div
              style={{
                display: 'inline-flex',
                backgroundColor: '#F5F3EE',
                borderRadius: '8px',
                padding: '2px',
              }}
            >
              <button
                type="button"
                onClick={() => setRightMode('activity')}
                style={{
                  border: 'none',
                  borderRadius: '6px',
                  padding: '4px 9px',
                  fontSize: '0.72rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                  backgroundColor: effectiveRightMode === 'activity' ? '#FFFFFF' : 'transparent',
                  color: effectiveRightMode === 'activity' ? '#0F172A' : '#64748B',
                }}
              >
                Live Feed
              </button>
              <button
                type="button"
                onClick={() => setRightMode('quickstart')}
                style={{
                  border: 'none',
                  borderRadius: '6px',
                  padding: '4px 9px',
                  fontSize: '0.72rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                  backgroundColor: effectiveRightMode === 'quickstart' ? '#FFFFFF' : 'transparent',
                  color: effectiveRightMode === 'quickstart' ? '#0F172A' : '#64748B',
                }}
              >
                Quickstart
              </button>
            </div>
          </div>

          {effectiveRightMode === 'quickstart' ? (
            /* BrowserStack-inspired 2x2 capability grid + primary CTAs */
            <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
              <p style={{ margin: 0, fontSize: '0.82rem', color: '#475569', lineHeight: 1.45 }}>
                Ground AI answers and guard MCP agent actions with verified, source-linked enterprise policies.
              </p>

              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))',
                  gap: '10px',
                }}
              >
                {[
                  {
                    icon: FileText,
                    title: 'Verified Knowledge',
                    desc: 'Extract structured claims from PDFs & connectors with full citations.',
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
                    desc: 'Trace every query, claim lineage, and agent decision end-to-end.',
                  },
                ].map((item) => {
                  const Icon = item.icon;
                  return (
                    <div
                      key={item.title}
                      style={{
                        padding: '10px 12px',
                        borderRadius: '10px',
                        backgroundColor: '#FAF8F5',
                        border: '1px solid #EFECE6',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '4px',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.8rem', fontWeight: 700, color: '#1E293B' }}>
                        <Icon size={14} color="#EA580C" />
                        {item.title}
                      </div>
                      <div style={{ fontSize: '0.73rem', color: '#64748B', lineHeight: 1.4 }}>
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
                    fontSize: '0.8rem',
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
                    fontSize: '0.8rem',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  Connect MCP Client
                </button>
              </div>
            </div>
          ) : stats.recentTelemetry.length === 0 ? (
            <div
              style={{
                padding: '22px 16px',
                borderRadius: '10px',
                backgroundColor: '#FAF8F5',
                border: '1px dashed #E2DDD5',
                textAlign: 'center',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: '6px',
              }}
            >
              <Bot size={22} color="#64748B" />
              <div style={{ fontSize: '0.88rem', fontWeight: 600, color: '#1E293B' }}>
                No MCP tool calls recorded yet
              </div>
              <div style={{ fontSize: '0.78rem', color: '#64748B' }}>
                Connect Claude Desktop, Cursor, or run a test in MCP & Agent Hub to see live verdicts here.
              </div>
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              {stats.recentTelemetry.slice(0, 5).map((ev, idx) => {
                const verdict = (ev.verdict || 'ALLOW').toUpperCase();
                const badgeStyle =
                  verdict === 'BLOCK' || verdict === 'DENY'
                    ? { bg: '#FEE2E2', color: '#B91C1C' }
                    : verdict === 'REQUIRE_REVIEW'
                      ? { bg: '#FEF3C7', color: '#B45309' }
                      : { bg: '#DCFCE7', color: '#15803D' };

                return (
                  <div
                    key={ev.id || idx}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: '10px',
                      padding: '9px 12px',
                      borderRadius: '9px',
                      backgroundColor: '#FAF8F5',
                      border: '1px solid #EFECE6',
                    }}
                  >
                    <div style={{ minWidth: 0 }}>
                      <div
                        style={{
                          fontSize: '0.82rem',
                          fontWeight: 600,
                          color: '#0F172A',
                          whiteSpace: 'nowrap',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                        }}
                      >
                        {ev.tool_name || 'mcp_tool'}
                      </div>
                      <div style={{ fontSize: '0.72rem', color: '#64748B' }}>
                        {ev.actor_role || 'agent'} • {formatRelativeTime(ev.created_at)}
                      </div>
                    </div>
                    <span
                      style={{
                        flexShrink: 0,
                        padding: '3px 9px',
                        borderRadius: '999px',
                        fontSize: '0.7rem',
                        fontWeight: 700,
                        backgroundColor: badgeStyle.bg,
                        color: badgeStyle.color,
                      }}
                    >
                      {verdict}
                    </span>
                  </div>
                );
              })}
              <button
                type="button"
                onClick={() => onNavigate?.('integrations')}
                style={{
                  alignSelf: 'flex-start',
                  border: 'none',
                  background: 'none',
                  padding: '2px 0 0 0',
                  color: '#EA580C',
                  fontSize: '0.78rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                Open MCP Telemetry →
              </button>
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
          border: '1px solid #EAE5DD',
          borderRadius: '14px',
          padding: '14px 18px',
          display: 'flex',
          flexDirection: 'column',
          gap: '10px',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.84rem', fontWeight: 700, color: '#1E293B' }}>
          <Zap size={15} color="#EA580C" />
          Quick Actions
        </div>
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: '10px',
          }}
        >
          {[
            {
              label: 'Upload Document',
              icon: FolderUp,
              onClick: () => onNavigate?.('ingestion', { docView: 'folders' }),
            },
            {
              label: 'Connect Source',
              icon: Link2,
              onClick: () => onNavigate?.('ingestion', { docView: 'connectors' }),
            },
            {
              label: 'Create MCP Token',
              icon: KeyRound,
              onClick: () => onNavigate?.('mcp', { mcpSubView: 'configs' }),
            },
            {
              label: 'View Audit Log',
              icon: History,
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
                  justifyContent: 'space-between',
                  padding: '10px 14px',
                  borderRadius: '10px',
                  border: '1px solid #EDE8E1',
                  backgroundColor: '#FAF8F5',
                  color: '#1E293B',
                  fontSize: '0.82rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                  <Icon size={15} color="#EA580C" />
                  {action.label}
                </span>
                <ArrowRight size={14} color="#94A3B8" />
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
