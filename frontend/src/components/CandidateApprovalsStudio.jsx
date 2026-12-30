import { fetchPages } from '../utils/apiClient.js';
import {
  REVIEW_PAGE_SIZE,
  buildReviewQueueUrl,
  sliceReviewPage,
  buildReviewScopeKey,
  createRequestGuard,
} from '../utils/reviewPagination.js';
import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import {
  ShieldCheck,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Edit3,
  Search,
  Filter,
  FileText,
  Folder,
  FolderOpen,
  ExternalLink,
  RefreshCw,
  Sparkles,
  ChevronRight,
  ChevronDown,
  Check,
  X,
  Trash2,
  SlidersHorizontal,
  ArrowUpRight,
  Layers,
  Inbox,
  UserCheck,
  Zap
} from 'lucide-react';
import PatternApprovalBoard from './PatternApprovalBoard';
import ClaimInspectorView from './ClaimInspectorView';
import {
  formatReadableClaim,
  humanizePredicate,
} from '../utils/claimDisplay';

export default function CandidateApprovalsStudio({
  activeOrg,
  activeWorkspace = null,
  token,
  user,
  showToast,
  initialDocId = null,
  onNavigateToDocument
}) {
  const [candidates, setCandidates] = useState([]);
  const [pageIndex, setPageIndex] = useState(0);
  const [retryPageIndex, setRetryPageIndex] = useState(null);
  const [hasMore, setHasMore] = useState(false);
  const [queueError, setQueueError] = useState(null);
  const [summary, setSummary] = useState(null);
  const [documents, setDocuments] = useState([]);
  const [folders, setFolders] = useState([]);
  const [selectedDocFilter, setSelectedDocFilter] = useState(initialDocId || 'all');
  const [docPickerOpen, setDocPickerOpen] = useState(false);
  const [docPickerSearch, setDocPickerSearch] = useState('');
  const [collapsedFolders, setCollapsedFolders] = useState(() => new Set());
  const docPickerRef = useRef(null);
  const queueGuardRef = useRef(null);
  if (!queueGuardRef.current) queueGuardRef.current = createRequestGuard();
  const [selectedClaimId, setSelectedClaimId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [actionLoading, setActionLoading] = useState(false);
  const [batchActionLoading, setBatchActionLoading] = useState(false);

  // View Mode: 'patterns' (10-minute batch adjudication) vs 'stream' (individual HITL)
  const [viewMode, setViewMode] = useState('patterns');
  const [activeBatchSection, setActiveBatchSection] = useState('ready'); // 'ready' | 'held' | 'certified'
  const [batchCounts, setBatchCounts] = useState({ ready: 0, held: 0, certified: 0 });

  // Search & Filters
  const [searchQuery, setSearchQuery] = useState('');
  const [trustFilter, setTrustFilter] = useState('all'); // 'all' | 'high' | 'med' | 'low'
  const [predicateFilter, setPredicateFilter] = useState('all');
  const [categoryFilter, setCategoryFilter] = useState('all');
  const [patternCategories, setPatternCategories] = useState([]);

  // Inline editing state
  const [editingClaimId, setEditingClaimId] = useState(null);
  const [editForm, setEditForm] = useState({
    claim_text: '',
    subject: '',
    predicate: '',
    object: ''
  });

  const orgId = activeOrg?.id || '11111111-1111-1111-1111-111111111111';
  const workspaceId = activeWorkspace?.id || (typeof window !== 'undefined' ? window.trulinWorkspaceId : '') || '';
  const scopeKey = useMemo(
    () => buildReviewScopeKey({ orgId, workspaceId, documentId: selectedDocFilter, token }),
    [orgId, workspaceId, selectedDocFilter, token]
  );
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;

  // 1a. Fetch a single bounded server-side page of the review queue (TR-008)
  const fetchQueuePage = useCallback(async (targetPageIndex = 0, { advanceOnSuccess = false } = {}) => {
    const reqScope = scopeKeyRef.current;
    const { token: reqToken, signal } = queueGuardRef.current.begin();
    setLoading(true);
    setQueueError(null);
    try {
      const headers = {};
      if (token) headers['Authorization'] = `Bearer ${token}`;
      const offset = Math.max(0, targetPageIndex) * REVIEW_PAGE_SIZE;
      const queueUrl = buildReviewQueueUrl({
        orgId,
        documentId: selectedDocFilter,
        offset,
        pageSize: REVIEW_PAGE_SIZE,
      });
      const res = await fetch(queueUrl, { headers, signal });
      if (!queueGuardRef.current.isCurrent(reqToken) || scopeKeyRef.current !== reqScope) return;
      if (!res.ok) {
        throw new Error(`Review queue request failed (${res.status})`);
      }
      const rawRows = await res.json();
      if (!queueGuardRef.current.isCurrent(reqToken) || scopeKeyRef.current !== reqScope) return;
      const { items, hasMore: more } = sliceReviewPage(rawRows, REVIEW_PAGE_SIZE);
      if (items.length === 0 && targetPageIndex > 0) {
        // Clamp back to previous page if records were removed concurrently
        setHasMore(false);
        return fetchQueuePage(targetPageIndex - 1, { advanceOnSuccess: true });
      }
      setCandidates(items);
      setHasMore(more);
      setRetryPageIndex(null);
      if (advanceOnSuccess || targetPageIndex === 0) {
        setPageIndex(targetPageIndex);
      }
      setSelectedClaimId((prev) => (prev && items.some((c) => c.id === prev) ? prev : (items[0]?.id || null)));
    } catch (err) {
      if (err?.name === 'AbortError') return;
      if (!queueGuardRef.current.isCurrent(reqToken) || scopeKeyRef.current !== reqScope) return;
      console.error('Failed to fetch candidate review queue page:', err);
      setRetryPageIndex(targetPageIndex);
      setQueueError(err?.message || 'Error loading review queue page');
      showToast?.('Error loading review queue', 'error');
    } finally {
      if (queueGuardRef.current.isCurrent(reqToken) && scopeKeyRef.current === reqScope) {
        setLoading(false);
      }
    }
  }, [orgId, token, selectedDocFilter, showToast]);

  // 1b. Fetch summary, documents & folders for current scope
  const fetchMeta = useCallback(async () => {
    const reqScope = scopeKeyRef.current;
    try {
      const headers = {};
      if (token) headers['Authorization'] = `Bearer ${token}`;
      const [sumRes, docsData, foldersRes] = await Promise.all([
        fetch(`/v1/review/summary?organization_id=${orgId}`, { headers }),
        fetchPages(`/v1/documents?organization_id=${orgId}&limit=500`, { headers }),
        fetch(`/v1/folders?organization_id=${orgId}&tree=false`, { headers }).catch(() => null),
      ]);
      if (scopeKeyRef.current !== reqScope) return;
      if (sumRes.ok) {
        const sumData = await sumRes.json();
        if (scopeKeyRef.current === reqScope) setSummary(sumData);
      }
      if (scopeKeyRef.current === reqScope) setDocuments(docsData);
      if (foldersRes && foldersRes.ok) {
        const foldersData = await foldersRes.json();
        if (scopeKeyRef.current === reqScope) setFolders(Array.isArray(foldersData) ? foldersData : []);
      }
    } catch (err) {
      if (err?.name !== 'AbortError') {
        console.error('Failed to fetch review metadata:', err);
      }
    }
  }, [orgId, token]);

  const fetchData = useCallback(async () => {
    await Promise.all([fetchQueuePage(pageIndex, { advanceOnSuccess: true }), fetchMeta()]);
  }, [fetchQueuePage, fetchMeta, pageIndex]);

  // Synchronously reset pagination & clear protected state whenever org, workspace, filter, or session changes
  useEffect(() => {
    queueGuardRef.current.abort();
    setCandidates([]);
    setSelectedClaimId(null);
    setSummary(null);
    setDocuments([]);
    setFolders([]);
    setPageIndex(0);
    setRetryPageIndex(null);
    setHasMore(false);
    setQueueError(null);
    if (!token) {
      setLoading(false);
      return;
    }
    fetchQueuePage(0, { advanceOnSuccess: true });
    fetchMeta();
    return () => {
      queueGuardRef.current.abort();
    };
  }, [scopeKey, token]); // eslint-disable-line react-hooks/exhaustive-deps

  // Sync initialDocId if changed
  useEffect(() => {
    if (initialDocId) {
      setSelectedDocFilter(initialDocId);
    }
  }, [initialDocId]);

  // Close folder/file picker on outside click or Escape
  useEffect(() => {
    if (!docPickerOpen) return;
    const onMouseDown = (e) => {
      if (docPickerRef.current && !docPickerRef.current.contains(e.target)) {
        setDocPickerOpen(false);
      }
    };
    const onKeyDown = (e) => {
      if (e.key === 'Escape') setDocPickerOpen(false);
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [docPickerOpen]);

  // Document title lookup map
  const docMap = useMemo(() => {
    const map = {};
    for (const d of documents) {
      map[d.id] = d.title || d.file_name || 'Document';
    }
    return map;
  }, [documents]);

  // Group documents by folder for the folder-tree picker
  const groupedFolderDocs = useMemo(() => {
    const q = docPickerSearch.trim().toLowerCase();
    const folderNameById = {};
    folders.forEach(f => {
      folderNameById[f.id] = f.name || 'Folder';
    });

    const buckets = new Map();
    documents.forEach(d => {
      const fid = d.folder_id || '__unassigned__';
      const fname = d.folder_id ? (folderNameById[d.folder_id] || d.folder_name || 'Folder') : 'General / Unassigned';
      const title = (d.title || d.file_name || 'Document').toLowerCase();
      if (q && !title.includes(q) && !fname.toLowerCase().includes(q)) return;
      if (!buckets.has(fid)) {
        buckets.set(fid, { folderId: fid, folderName: fname, docs: [] });
      }
      buckets.get(fid).docs.push(d);
    });

    return Array.from(buckets.values()).sort((a, b) => {
      if (a.folderId === '__unassigned__') return 1;
      if (b.folderId === '__unassigned__') return -1;
      return a.folderName.localeCompare(b.folderName);
    });
  }, [documents, folders, docPickerSearch]);

  // Dynamic list of unique predicates
  const uniquePredicates = useMemo(() => {
    const set = new Set();
    candidates.forEach(c => {
      if (c.predicate) set.add(c.predicate);
    });
    return Array.from(set).sort();
  }, [candidates]);

  // Combined available categories from patterns and candidate predicates
  const availableCategories = useMemo(() => {
    const set = new Set(patternCategories);
    candidates.forEach(c => {
      if (c.predicate) set.add(c.predicate);
      if (c.claim_type) set.add(c.claim_type);
    });
    return Array.from(set).sort();
  }, [patternCategories, candidates]);

  // Filtered candidate claims
  const filteredCandidates = useMemo(() => {
    return candidates.filter(cl => {
      // Search query filter
      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase().trim();
        const textMatch = (cl.claim_text || '').toLowerCase().includes(q);
        const subjMatch = (cl.subject || '').toLowerCase().includes(q);
        const predMatch = (cl.predicate || '').toLowerCase().includes(q);
        const objMatch = (cl.object || '').toLowerCase().includes(q);
        const docMatch = (docMap[cl.document_id] || '').toLowerCase().includes(q);
        if (!textMatch && !subjMatch && !predMatch && !objMatch && !docMatch) return false;
      }

      // Trust tier filter
      const trust = cl.effective_trust_score ?? cl.confidence ?? 0.85;
      if (trustFilter === 'high' && trust < 0.90) return false;
      if (trustFilter === 'med' && (trust < 0.80 || trust >= 0.90)) return false;
      if (trustFilter === 'low' && trust >= 0.80) return false;

      // Category / Predicate filter
      if (categoryFilter !== 'all' && cl.predicate !== categoryFilter && cl.claim_type !== categoryFilter) return false;
      if (predicateFilter !== 'all' && cl.predicate !== predicateFilter) return false;

      return true;
    });
  }, [candidates, searchQuery, trustFilter, predicateFilter, categoryFilter, docMap]);

  // Active selected claim object
  const activeClaim = useMemo(() => {
    if (!selectedClaimId) return filteredCandidates[0] || null;
    return candidates.find(c => c.id === selectedClaimId) || filteredCandidates[0] || null;
  }, [candidates, filteredCandidates, selectedClaimId]);

  // 2. Action Handler: Approve, Reject, Edit
  const handleReviewAction = async (claimId, action, customData = {}) => {
    if (!claimId) return;
    setActionLoading(true);

    try {
      const headers = { 'Content-Type': 'application/json' };
      if (token) headers['Authorization'] = `Bearer ${token}`;

      const payload = {
        action,
        reviewer_id: user?.id || null,
        reviewer_notes: customData.notes || `HITL ${action.toUpperCase()} action in Context Curator`
      };

      if (action === 'edit') {
        payload.edited_claim_text = customData.claim_text || editForm.claim_text;
        payload.edited_subject = customData.subject || editForm.subject;
        payload.edited_predicate = customData.predicate || editForm.predicate;
        payload.edited_object = customData.object || editForm.object;
      }

      const res = await fetch(`/v1/review/${claimId}/action`, {
        method: 'POST',
        headers,
        body: JSON.stringify(payload)
      });

      if (res.ok) {
        showToast?.(
          action === 'approve'
            ? '✓ Candidate claim certified & verified!'
            : action === 'reject'
            ? 'Claim rejected from policy baseline.'
            : '✓ Claim updated & certified!',
          action === 'reject' ? 'warning' : 'success'
        );

        // Optimistically remove from candidate queue
        setCandidates(prev => prev.filter(c => c.id !== claimId));
        setEditingClaimId(null);

        // Advance to next claim
        const nextIndex = filteredCandidates.findIndex(c => c.id === claimId);
        if (nextIndex >= 0 && nextIndex < filteredCandidates.length - 1) {
          setSelectedClaimId(filteredCandidates[nextIndex + 1].id);
        } else if (filteredCandidates.length > 1) {
          setSelectedClaimId(filteredCandidates[0].id);
        } else {
          setSelectedClaimId(null);
        }

        // Refresh summary metrics and current page from server
        fetch(`/v1/review/summary?organization_id=${orgId}`, { headers })
          .then(r => r.ok && r.json())
          .then(s => s && setSummary(s))
          .catch(() => {});
        fetchQueuePage(pageIndex, { advanceOnSuccess: true });
      } else {
        const err = await res.json();
        showToast?.(err.detail || 'Failed to process claim review', 'error');
      }
    } catch (err) {
      console.error('Error applying review action:', err);
      showToast?.('Network error applying action', 'error');
    } finally {
      setActionLoading(false);
    }
  };

  // 3. Batch Action: Auto-approve high trust candidates
  const handleBatchApproveHighTrust = async () => {
    const highTrust = candidates.filter(c => (c.effective_trust_score ?? c.confidence ?? 0.85) >= 0.95);
    if (highTrust.length === 0) {
      showToast?.('No candidate claims with >=95% trust available for auto-certification.', 'info');
      return;
    }

    if (!window.confirm(`Auto-approve and certify all ${highTrust.length} high-trust candidates (>=95% confidence)?`)) {
      return;
    }

    setBatchActionLoading(true);
    let successCount = 0;

    for (const c of highTrust) {
      try {
        const res = await fetch(`/v1/review/${c.id}/action`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            action: 'approve',
            reviewer_id: user?.id || null,
            reviewer_notes: 'Batch auto-approval of >=95% confidence candidate claims'
          })
        });
        if (res.ok) successCount++;
      } catch (err) {
        console.error('Failed to auto-approve claim:', c.id, err);
      }
    }

    setBatchActionLoading(false);
    showToast?.(`Successfully certified ${successCount} high-trust claims!`, 'success');
    fetchData();
  };

  // Metrics calculation
  const queuedCount = summary?.total_queued_for_review ?? candidates.length;
  const approvedCount = summary?.approved_claims_count ?? 0;
  const rejectedCount = summary?.rejected_claims_count ?? 0;
  const totalMetricsCount = queuedCount + approvedCount + rejectedCount;

  const queuedPct = totalMetricsCount > 0 ? Math.round((queuedCount / totalMetricsCount) * 100) : 0;
  const approvedPct = totalMetricsCount > 0 ? Math.round((approvedCount / totalMetricsCount) * 100) : 0;
  const rejectedPct = totalMetricsCount > 0 ? Math.round((rejectedCount / totalMetricsCount) * 100) : 0;

  const throughputRate = summary?.review_throughput_rate ?? (totalMetricsCount > 0 ? (approvedCount + rejectedCount) / totalMetricsCount : 0.0);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', width: '100%', minHeight: '620px' }}>

      {/* ── COMPACT TOP FILTER & ACTION BAR ── */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', flex: 1 }}>
          <div style={{ position: 'relative', width: '240px' }}>
            <Search size={14} style={{ position: 'absolute', left: '10px', top: '50%', transform: 'translateY(-50%)', color: '#94A3B8' }} />
            <input
              type="text"
              placeholder="Filter by keyword, actor, or predicate..."
              value={searchQuery}
              onChange={e => setSearchQuery(e.target.value)}
              style={{
                width: '100%',
                height: '34px',
                padding: '0 26px 0 30px',
                fontSize: '0.76rem',
                border: '1px solid #E8E3DC',
                borderRadius: '9px',
                background: '#FFFFFF',
                outline: 'none',
                boxSizing: 'border-box',
                color: '#0F172A'
              }}
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery('')}
                style={{
                  position: 'absolute',
                  right: '8px',
                  top: '50%',
                  transform: 'translateY(-50%)',
                  background: 'none',
                  border: 'none',
                  cursor: 'pointer',
                  color: '#94A3B8',
                  padding: 0
                }}
              >
                <X size={12} />
              </button>
            )}
          </div>

          {/* Folder-Grouped Searchable Document Picker */}
          <div ref={docPickerRef} style={{ position: 'relative' }}>
            <button
              type="button"
              onClick={() => setDocPickerOpen(prev => !prev)}
              style={{
                height: '34px',
                padding: '0 10px',
                fontSize: '0.76rem',
                fontWeight: 600,
                color: selectedDocFilter !== 'all' ? '#EA580C' : '#0F172A',
                background: selectedDocFilter !== 'all' ? '#FFF7ED' : '#FFFFFF',
                border: selectedDocFilter !== 'all' ? '1px solid #F5982C' : '1px solid #E8E3DC',
                borderRadius: '9px',
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '7px',
                maxWidth: '250px',
                transition: 'all 0.15s ease'
              }}
              title="Browse folders and pick a document"
            >
              <FolderOpen size={14} style={{ color: '#EA580C', flexShrink: 0 }} />
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {selectedDocFilter === 'all'
                  ? `All Documents (${documents.length})`
                  : (docMap[selectedDocFilter] || 'Selected Document')}
              </span>
              {selectedDocFilter !== 'all' && (
                <span
                  role="button"
                  tabIndex={0}
                  onClick={(e) => {
                    e.stopPropagation();
                    setSelectedDocFilter('all');
                  }}
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    color: '#EA580C',
                    padding: '1px',
                    borderRadius: '4px'
                  }}
                  title="Clear document filter"
                >
                  <X size={12} />
                </span>
              )}
              <ChevronDown size={13} style={{ color: '#94A3B8', flexShrink: 0 }} />
            </button>

            {docPickerOpen && (
              <div style={{
                position: 'absolute',
                top: '39px',
                left: 0,
                width: '340px',
                maxHeight: '420px',
                background: '#FFFFFF',
                border: '1px solid #E8E3DC',
                borderRadius: '12px',
                boxShadow: '0 12px 32px rgba(15, 23, 42, 0.12)',
                zIndex: 60,
                display: 'flex',
                flexDirection: 'column',
                overflow: 'hidden'
              }}>
                {/* Search inside folders/files */}
                <div style={{ padding: '8px', borderBottom: '1px solid #EFECE6', background: '#FAF8F5' }}>
                  <div style={{ position: 'relative' }}>
                    <Search size={13} style={{ position: 'absolute', left: '9px', top: '50%', transform: 'translateY(-50%)', color: '#94A3B8' }} />
                    <input
                      type="text"
                      autoFocus
                      placeholder="Search folders or files..."
                      value={docPickerSearch}
                      onChange={e => setDocPickerSearch(e.target.value)}
                      style={{
                        width: '100%',
                        height: '30px',
                        padding: '0 24px 0 28px',
                        fontSize: '0.74rem',
                        border: '1px solid #E8E3DC',
                        borderRadius: '7px',
                        background: '#FFFFFF',
                        outline: 'none',
                        boxSizing: 'border-box',
                        color: '#0F172A'
                      }}
                    />
                    {docPickerSearch && (
                      <button
                        type="button"
                        onClick={() => setDocPickerSearch('')}
                        style={{ position: 'absolute', right: '7px', top: '50%', transform: 'translateY(-50%)', background: 'none', border: 'none', cursor: 'pointer', color: '#94A3B8', padding: 0 }}
                      >
                        <X size={12} />
                      </button>
                    )}
                  </div>
                </div>

                {/* Scrollable Folder & File Tree */}
                <div style={{ overflowY: 'auto', flex: 1, padding: '6px' }}>
                  {/* All Documents Option */}
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedDocFilter('all');
                      setDocPickerOpen(false);
                    }}
                    style={{
                      width: '100%',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '8px',
                      padding: '7px 8px',
                      borderRadius: '7px',
                      border: 'none',
                      background: selectedDocFilter === 'all' ? '#FFF7ED' : 'transparent',
                      color: selectedDocFilter === 'all' ? '#EA580C' : '#0F172A',
                      fontSize: '0.74rem',
                      fontWeight: selectedDocFilter === 'all' ? 700 : 600,
                      cursor: 'pointer',
                      textAlign: 'left',
                      marginBottom: '4px'
                    }}
                  >
                    <Layers size={13} style={{ color: '#EA580C', flexShrink: 0 }} />
                    <span style={{ flex: 1 }}>All Documents</span>
                    <span style={{ fontSize: '0.68rem', color: '#64748B', fontWeight: 700 }}>{documents.length}</span>
                  </button>

                  <div style={{ height: '1px', background: '#EFECE6', margin: '4px 4px 6px 4px' }} />

                  {groupedFolderDocs.length === 0 ? (
                    <div style={{ padding: '18px 10px', textAlign: 'center', fontSize: '0.74rem', color: '#94A3B8' }}>
                      No folders or files match "{docPickerSearch}"
                    </div>
                  ) : (
                    groupedFolderDocs.map(group => {
                      const isCollapsed = !docPickerSearch.trim() && collapsedFolders.has(group.folderId);
                      return (
                        <div key={group.folderId} style={{ marginBottom: '4px' }}>
                          {/* Folder Row */}
                          <button
                            type="button"
                            onClick={() => {
                              setCollapsedFolders(prev => {
                                const next = new Set(prev);
                                if (next.has(group.folderId)) next.delete(group.folderId);
                                else next.add(group.folderId);
                                return next;
                              });
                            }}
                            style={{
                              width: '100%',
                              display: 'flex',
                              alignItems: 'center',
                              gap: '6px',
                              padding: '5px 6px',
                              borderRadius: '6px',
                              border: 'none',
                              background: 'transparent',
                              color: '#334155',
                              fontSize: '0.72rem',
                              fontWeight: 700,
                              cursor: 'pointer',
                              textAlign: 'left'
                            }}
                            onMouseEnter={e => { e.currentTarget.style.background = '#FAF8F5'; }}
                            onMouseLeave={e => { e.currentTarget.style.background = 'transparent'; }}
                          >
                            {isCollapsed ? (
                              <ChevronRight size={13} style={{ color: '#94A3B8', flexShrink: 0 }} />
                            ) : (
                              <ChevronDown size={13} style={{ color: '#94A3B8', flexShrink: 0 }} />
                            )}
                            {isCollapsed ? (
                              <Folder size={13} style={{ color: '#EA580C', flexShrink: 0 }} />
                            ) : (
                              <FolderOpen size={13} style={{ color: '#EA580C', flexShrink: 0 }} />
                            )}
                            <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                              {group.folderName}
                            </span>
                            <span style={{ fontSize: '0.66rem', color: '#94A3B8', fontWeight: 700 }}>
                              {group.docs.length}
                            </span>
                          </button>

                          {/* Files inside Folder */}
                          {!isCollapsed && (
                            <div style={{ paddingLeft: '18px', display: 'flex', flexDirection: 'column', gap: '1px', marginTop: '2px' }}>
                              {group.docs.map(d => {
                                const isDocSelected = selectedDocFilter === d.id;
                                return (
                                  <button
                                    key={d.id}
                                    type="button"
                                    onClick={() => {
                                      setSelectedDocFilter(d.id);
                                      setDocPickerOpen(false);
                                    }}
                                    style={{
                                      width: '100%',
                                      display: 'flex',
                                      alignItems: 'center',
                                      gap: '7px',
                                      padding: '5px 8px',
                                      borderRadius: '6px',
                                      border: 'none',
                                      background: isDocSelected ? '#FFF7ED' : 'transparent',
                                      color: isDocSelected ? '#EA580C' : '#334155',
                                      fontSize: '0.72rem',
                                      fontWeight: isDocSelected ? 700 : 500,
                                      cursor: 'pointer',
                                      textAlign: 'left'
                                    }}
                                    onMouseEnter={e => { if (!isDocSelected) e.currentTarget.style.background = '#FAF8F5'; }}
                                    onMouseLeave={e => { if (!isDocSelected) e.currentTarget.style.background = 'transparent'; }}
                                  >
                                    <FileText size={12} style={{ color: isDocSelected ? '#EA580C' : '#94A3B8', flexShrink: 0 }} />
                                    <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                      {d.title || d.file_name}
                                    </span>
                                    {isDocSelected && <Check size={12} style={{ color: '#EA580C', flexShrink: 0 }} />}
                                  </button>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            )}
          </div>

          <select
            value={categoryFilter}
            onChange={e => setCategoryFilter(e.target.value)}
            style={{
              height: '34px',
              padding: '0 10px',
              fontSize: '0.76rem',
              fontWeight: 600,
              border: '1px solid #E8E3DC',
              borderRadius: '9px',
              background: '#FFFFFF',
              outline: 'none',
              cursor: 'pointer',
              color: '#334155',
              minWidth: '170px'
            }}
          >
            <option value="all">All Categories</option>
            {availableCategories.map(cat => (
              <option key={cat} value={cat}>{cat}</option>
            ))}
          </select>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <button
            type="button"
            onClick={fetchData}
            disabled={loading}
            style={{
              width: '34px',
              height: '34px',
              borderRadius: '9px',
              border: '1px solid #E8E3DC',
              background: '#FFFFFF',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              cursor: loading ? 'not-allowed' : 'pointer',
              color: '#64748B',
              transition: 'all 0.15s ease'
            }}
            title="Refresh review queue"
          >
            <RefreshCw size={14} className={loading ? 'spin' : ''} />
          </button>

          <button
            type="button"
            onClick={handleBatchApproveHighTrust}
            disabled={batchActionLoading || loading}
            style={{
              height: '34px',
              padding: '0 13px',
              borderRadius: '9px',
              border: 'none',
              background: 'linear-gradient(135deg, #FFAB4A 0%, #EA580C 100%)',
              color: '#FFFFFF',
              fontSize: '0.76rem',
              fontWeight: 700,
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              cursor: (batchActionLoading || loading) ? 'not-allowed' : 'pointer',
              boxShadow: '0 2px 8px rgba(234, 88, 12, 0.24)',
              opacity: (batchActionLoading || loading) ? 0.65 : 1,
              transition: 'all 0.15s ease'
            }}
          >
            <Sparkles size={13} />
            <span>{batchActionLoading ? 'Certifying...' : 'Auto-Certify ≥95%'}</span>
          </button>
        </div>
      </div>

      {/* ── MAIN APPROVAL QUEUE WHITE CARD ── */}
      <div style={{
        background: '#FFFFFF',
        border: '1px solid #E8E3DC',
        borderRadius: '12px',
        padding: 0,
        overflow: 'hidden',
        display: 'flex',
        flexDirection: 'column',
        gap: 0,
        boxShadow: '0 4px 16px rgba(15, 23, 42, 0.04)',
        width: '100%',
        boxSizing: 'border-box'
      }}>
        {/* Card Header: Title + View Mode Toggle (at top) + Category Filter */}
        <div style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '10px',
          flexWrap: 'wrap',
          padding: '10px 14px',
          borderBottom: '1px solid #E8E3DC'
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <div style={{
                width: '26px',
                height: '26px',
                borderRadius: '7px',
                background: '#FFF7ED',
                border: '1px solid #FED7AA',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                color: '#EA580C'
              }}>
                <Layers size={14} />
              </div>
              <span style={{ fontSize: '0.88rem', fontWeight: 800, color: '#0F172A' }}>
                Approval Queue
              </span>
            </div>

            {/* Segmented Toggle at Top: Batch Patterns | Individual Stream */}
            <div style={{
              display: 'inline-flex',
              alignItems: 'center',
              background: '#FAF8F5',
              border: '1px solid #E8E3DC',
              padding: '2px',
              borderRadius: '8px',
              gap: '2px'
            }}>
              <button
                type="button"
                onClick={() => setViewMode('patterns')}
                style={{
                  padding: '4px 11px',
                  fontSize: '0.72rem',
                  fontWeight: viewMode === 'patterns' ? 700 : 600,
                  color: viewMode === 'patterns' ? '#FFFFFF' : '#64748B',
                  background: viewMode === 'patterns' ? 'linear-gradient(135deg, #FFAB4A 0%, #EA580C 100%)' : 'transparent',
                  border: 'none',
                  borderRadius: '6px',
                  cursor: 'pointer',
                  transition: 'all 0.15s ease'
                }}
              >
                Batch Patterns
              </button>
              <button
                type="button"
                onClick={() => setViewMode('stream')}
                style={{
                  padding: '4px 11px',
                  fontSize: '0.72rem',
                  fontWeight: viewMode === 'stream' ? 700 : 600,
                  color: viewMode === 'stream' ? '#FFFFFF' : '#64748B',
                  background: viewMode === 'stream' ? 'linear-gradient(135deg, #FFAB4A 0%, #EA580C 100%)' : 'transparent',
                  border: 'none',
                  borderRadius: '6px',
                  cursor: 'pointer',
                  transition: 'all 0.15s ease'
                }}
              >
                Individual Stream ({filteredCandidates.length})
              </button>
            </div>
          </div>
        </div>

        {/* 2-Column Body: Flush Line-Separated Left Sub-Menu + Right Queue Content */}
        <div style={{ display: 'flex', alignItems: 'stretch', gap: 0, width: '100%' }}>

          {/* ── COMPACT LINE-SEPARATED LEFT SUB-MENU (Lines meet flush with borderRight) ── */}
          {viewMode === 'patterns' && (
            <aside style={{
              width: '205px',
              flexShrink: 0,
              borderRight: '1px solid #E8E3DC',
              padding: 0,
              display: 'flex',
              flexDirection: 'column'
            }}>
              {[
                { id: 'ready', label: 'Ready for Batch Approval', count: batchCounts.ready, icon: CheckCircle2 },
                { id: 'held', label: 'Held for Safety Review', count: batchCounts.held, icon: AlertTriangle },
                { id: 'certified', label: 'Certified Rules', count: (searchQuery.trim() || selectedDocFilter !== 'all') ? batchCounts.certified : (approvedCount || batchCounts.certified), icon: ShieldCheck },
              ].map((item) => {
                const Icon = item.icon;
                const isActive = activeBatchSection === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setActiveBatchSection(item.id)}
                    style={{
                      width: '100%',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '7px',
                      padding: '9px 12px',
                      background: 'transparent',
                      border: 'none',
                      borderLeft: isActive ? '3px solid #EA580C' : '3px solid transparent',
                      borderBottom: '1px solid #E8E3DC',
                      color: isActive ? '#EA580C' : '#334155',
                      cursor: 'pointer',
                      textAlign: 'left',
                      transition: 'color 0.15s ease, border-color 0.15s ease'
                    }}
                    onMouseEnter={e => {
                      if (!isActive) e.currentTarget.style.color = '#EA580C';
                    }}
                    onMouseLeave={e => {
                      if (!isActive) e.currentTarget.style.color = '#334155';
                    }}
                  >
                    <Icon size={13} style={{ color: isActive ? '#EA580C' : '#94A3B8', flexShrink: 0 }} />
                    <span style={{
                      flex: 1,
                      fontSize: '0.72rem',
                      fontWeight: isActive ? 700 : 500,
                      lineHeight: 1.25
                    }}>
                      {item.label}
                    </span>
                    <span style={{
                      fontSize: '0.66rem',
                      fontWeight: 700,
                      color: isActive ? '#EA580C' : '#64748B',
                      flexShrink: 0
                    }}>
                      {item.count}
                    </span>
                  </button>
                );
              })}
            </aside>
          )}

          {/* Main Content Area */}
          <div style={{ flex: 1, minWidth: 0, padding: viewMode === 'patterns' ? 0 : '12px 14px', display: 'flex', flexDirection: 'column', gap: '12px' }}>

          {/* View Mode 1: 3-Column Kanban Board */}
          {viewMode === 'patterns' ? (
            <PatternApprovalBoard
              activeOrg={activeOrg}
              token={token}
              user={user}
              showToast={showToast}
              selectedDocFilter={selectedDocFilter}
              documents={documents}
              searchQuery={searchQuery}
              categoryFilter={categoryFilter}
              activeSection={activeBatchSection}
              onCategoriesLoaded={setPatternCategories}
              onCountsChange={setBatchCounts}
              onReviewSuccess={fetchData}
            />
          ) : (
            /* View Mode 2: Individual Stream */
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              {/* Stream Trust Level sub-bar */}
              <div style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                background: '#FAF8F5',
                padding: '8px 12px',
                borderRadius: '8px',
                border: '1px solid #E8E3DC'
              }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{ fontSize: '0.72rem', fontWeight: 700, color: '#64748B', textTransform: 'uppercase' }}>
                    Trust Level:
                  </span>
                  <div style={{ display: 'inline-flex', background: '#E2E8F0', padding: '2px', borderRadius: '6px', gap: '2px' }}>
                    {[
                      { id: 'all', label: 'All Trust' },
                      { id: 'high', label: 'High (≥90%)' },
                      { id: 'med', label: 'Med (80-89%)' },
                      { id: 'low', label: 'Low (<80%)' }
                    ].map(pill => {
                      const isActive = trustFilter === pill.id;
                      return (
                        <button
                          key={pill.id}
                          type="button"
                          onClick={() => setTrustFilter(pill.id)}
                          style={{
                            padding: '3px 8px',
                            fontSize: '0.70rem',
                            fontWeight: isActive ? 700 : 500,
                            borderRadius: '4px',
                            border: 'none',
                            background: isActive ? '#FFFFFF' : 'transparent',
                            color: isActive ? '#0F172A' : '#64748B',
                            cursor: 'pointer',
                            boxShadow: isActive ? '0 1px 2px rgba(0,0,0,0.06)' : 'none'
                          }}
                        >
                          {pill.label}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div style={{ fontSize: '0.72rem', color: '#64748B' }}>
                  {filteredCandidates.length} candidate claims in stream
                </div>
              </div>
      {/* ── MAIN WORKSPACE: DUAL-PANE TRIAGE STREAM ── */}
      <div style={{
        display: 'flex',
        gap: '14px',
        flex: 1,
        minHeight: '480px',
        alignItems: 'stretch'
      }}>
        
        {/* ── LEFT PANE: CANDIDATE CLAIMS QUEUE (38% WIDTH) ── */}
        <div style={{
          width: '40%',
          minWidth: '320px',
          maxWidth: '460px',
          background: '#FFFFFF',
          borderRadius: '10px',
          border: '1px solid #E2E8F0',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden'
        }}>
          {/* Queue Header */}
          <div style={{
            padding: '10px 14px',
            borderBottom: '1px solid #E2E8F0',
            background: '#FAF8F5',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: '0.74rem',
            color: '#64748B',
            fontWeight: 700
          }}>
            <span>Candidates Queued ({filteredCandidates.length})</span>
            {selectedDocFilter !== 'all' && (
              <span style={{ fontSize: '0.68rem', color: '#0284C7', fontWeight: 600 }}>
                Scoped to Document
              </span>
            )}
          </div>

          {/* Claims Scroll List */}
          <div style={{ flex: 1, overflowY: 'auto', padding: '8px' }}>
            {queueError && !loading && (
              <div
                role="alert"
                data-testid="review-queue-error"
                style={{
                  margin: '4px 4px 8px 4px',
                  padding: '10px 12px',
                  borderRadius: '8px',
                  border: '1px solid #FECACA',
                  background: '#FEF2F2',
                  color: '#991B1B',
                  fontSize: '0.75rem',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: '8px',
                }}
              >
                <span>{queueError}</span>
                <button
                  type="button"
                  onClick={() => fetchQueuePage(retryPageIndex ?? pageIndex, { advanceOnSuccess: true })}
                  style={{
                    padding: '4px 10px',
                    borderRadius: '6px',
                    border: '1px solid #FCA5A5',
                    background: '#FFFFFF',
                    color: '#991B1B',
                    fontSize: '0.72rem',
                    fontWeight: 700,
                    cursor: 'pointer',
                    flexShrink: 0,
                  }}
                >
                  Retry
                </button>
              </div>
            )}
            {loading ? (
              <div style={{ textAlign: 'center', padding: '40px 10px', color: '#94A3B8', fontSize: '0.78rem' }}>
                <RefreshCw size={18} className="spin" style={{ margin: '0 auto 8px auto', display: 'block', color: '#2563EB' }} />
                <span>Loading candidate review queue...</span>
              </div>
            ) : filteredCandidates.length === 0 && !queueError ? (
              <div style={{ textAlign: 'center', padding: '50px 16px', color: '#64748B' }}>
                <CheckCircle2 size={32} style={{ color: '#16A34A', margin: '0 auto 10px auto', display: 'block' }} />
                <div style={{ fontSize: '0.86rem', fontWeight: 700, color: '#0F172A', marginBottom: '4px' }}>
                  Queue Fully Triaged!
                </div>
                <div style={{ fontSize: '0.76rem', color: '#64748B', maxWidth: '240px', margin: '0 auto' }}>
                  All candidate claims for this scope have been reviewed, certified, or rejected.
                </div>
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column' }}>
                {filteredCandidates.map(claim => {
                  const isSelected = activeClaim?.id === claim.id;
                  const trust = claim.effective_trust_score ?? claim.confidence ?? 0.85;
                  const trustPercent = Math.max(0, Math.min(100, Math.round(trust <= 1 ? trust * 100 : trust)));
                  const docTitle = docMap[claim.document_id] || 'Document';
                  const isDisputed = String(claim.status || '').toLowerCase() === 'conflicted';
                  const statusLabel = isDisputed ? 'Disputed' : 'Candidate';
                  const accentColor = isDisputed ? '#EF4444' : '#EA580C';

                  return (
                    <div
                      key={claim.id}
                      onClick={() => {
                        setSelectedClaimId(claim.id);
                        setEditingClaimId(null);
                      }}
                      style={{
                        padding: '12px 14px',
                        borderBottom: '1px solid #EFECE6',
                        background: isSelected ? '#FFF7ED' : '#FFFFFF',
                        cursor: 'pointer',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: '12px',
                        transition: 'background 0.15s ease'
                      }}
                      onMouseEnter={e => {
                        if (!isSelected) e.currentTarget.style.background = '#FAF8F5';
                      }}
                      onMouseLeave={e => {
                        if (!isSelected) e.currentTarget.style.background = '#FFFFFF';
                      }}
                    >
                      {/* Left: Claim Statement + Outlined Document Pill */}
                      <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: '6px' }}>
                        <div style={{
                          fontSize: '0.78rem',
                          fontWeight: isSelected ? 600 : 500,
                          color: '#0F172A',
                          lineHeight: 1.4,
                          display: '-webkit-box',
                          WebkitLineClamp: 2,
                          WebkitBoxOrient: 'vertical',
                          overflow: 'hidden'
                        }}>
                          {formatReadableClaim({
                            claimText: claim.claim_text,
                            subject: claim.subject,
                            predicate: claim.predicate,
                            object: claim.object,
                          })}
                        </div>
                        <span style={{
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '4px',
                          padding: '2px 8px',
                          borderRadius: '999px',
                          border: '1px solid #E2E8F0',
                          background: '#FAF8F5',
                          fontSize: '0.66rem',
                          color: '#475569',
                          maxWidth: '100%',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap'
                        }} title={docTitle}>
                          <FileText size={10} style={{ color: '#64748B', flexShrink: 0 }} />
                          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            {docTitle}{claim.page_number ? ` · p.${claim.page_number}` : ''}
                          </span>
                        </span>
                      </div>

                      {/* Right: Status Pill + Progress Bar & % */}
                      <div style={{
                        width: '104px',
                        flexShrink: 0,
                        display: 'flex',
                        flexDirection: 'column',
                        alignItems: 'flex-end',
                        gap: '7px'
                      }}>
                        <span style={{
                          fontSize: '0.64rem',
                          fontWeight: 700,
                          color: '#FFFFFF',
                          background: accentColor,
                          padding: '2px 8px',
                          borderRadius: '999px',
                          lineHeight: 1.25
                        }}>
                          {statusLabel}
                        </span>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', width: '100%' }}>
                          <div style={{ flex: 1, height: '4px', background: '#EDE8E0', borderRadius: '999px', overflow: 'hidden' }}>
                            <div style={{ width: `${trustPercent}%`, height: '100%', background: accentColor, borderRadius: '999px' }} />
                          </div>
                          <span style={{ fontSize: '0.66rem', fontWeight: 600, color: '#475569' }}>
                            {trustPercent}%
                          </span>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Bounded Server-Side Pagination Footer (TR-008) */}
          <nav
            aria-label="Review queue pagination"
            data-testid="review-queue-pagination"
            style={{
              padding: '8px 12px',
              borderTop: '1px solid #E2E8F0',
              background: '#FAF8F5',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: '8px',
              fontSize: '0.72rem',
              color: '#475569',
            }}
          >
            <button
              type="button"
              disabled={loading || pageIndex === 0}
              onClick={() => fetchQueuePage(Math.max(0, pageIndex - 1), { advanceOnSuccess: true })}
              style={{
                padding: '4px 10px',
                borderRadius: '6px',
                border: '1px solid #CBD5E1',
                background: loading || pageIndex === 0 ? '#F1F5F9' : '#FFFFFF',
                color: loading || pageIndex === 0 ? '#94A3B8' : '#0F172A',
                fontWeight: 600,
                cursor: loading || pageIndex === 0 ? 'not-allowed' : 'pointer',
              }}
            >
              Previous
            </button>
            <span data-testid="review-queue-page-status" style={{ fontWeight: 600, textAlign: 'center' }}>
              Page {pageIndex + 1}
              {candidates.length > 0
                ? ` · ${pageIndex * REVIEW_PAGE_SIZE + 1}–${pageIndex * REVIEW_PAGE_SIZE + candidates.length}`
                : ' · 0'}
              {typeof summary?.total_queued_for_review === 'number' && selectedDocFilter === 'all'
                ? ` of ${summary.total_queued_for_review}`
                : ''}
            </span>
            <button
              type="button"
              disabled={loading || !hasMore}
              onClick={() => fetchQueuePage(pageIndex + 1, { advanceOnSuccess: true })}
              style={{
                padding: '4px 10px',
                borderRadius: '6px',
                border: '1px solid #CBD5E1',
                background: loading || !hasMore ? '#F1F5F9' : '#FFFFFF',
                color: loading || !hasMore ? '#94A3B8' : '#0F172A',
                fontWeight: 600,
                cursor: loading || !hasMore ? 'not-allowed' : 'pointer',
              }}
            >
              Next
            </button>
          </nav>
        </div>

        {/* ── RIGHT PANE: DEEP-DIVE REVIEW & TRIAGE ACTION PANEL (60% WIDTH) ── */}
        <div style={{
          flex: 1,
          background: '#FFFFFF',
          borderRadius: '10px',
          border: '1px solid #E2E8F0',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden'
        }}>
          {activeClaim ? (
            <>
              {/* Header: Claim Title & Status */}
              <div style={{
                padding: '12px 18px',
                borderBottom: '1px solid #E2E8F0',
                background: '#FAF8F5',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: '8px'
              }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{
                    fontSize: '0.66rem',
                    fontWeight: 800,
                    textTransform: 'uppercase',
                    letterSpacing: '0.04em',
                    color: '#B45309',
                    background: '#FEF3C7',
                    padding: '2px 8px',
                    borderRadius: '12px',
                    border: '1px solid #FDE68A'
                  }}>
                    ⚠️ CANDIDATE FOR APPROVAL
                  </span>
                  <span style={{ fontSize: '0.74rem', color: '#64748B', fontWeight: 600 }}>
                    ID: {String(activeClaim.id || '').substring(0, 8)}...
                  </span>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  {activeClaim.document_id && onNavigateToDocument && (
                    <button
                      type="button"
                      onClick={() => onNavigateToDocument(activeClaim.document_id)}
                      style={{
                        padding: '3px 8px',
                        fontSize: '0.70rem',
                        fontWeight: 600,
                        background: '#FFFFFF',
                        border: '1px solid #CBD5E1',
                        borderRadius: '5px',
                        color: '#0284C7',
                        cursor: 'pointer',
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '4px'
                      }}
                      title="View original document in Document Explorer"
                    >
                      <FileText size={11} />
                      <span>Locate in Doc ↗</span>
                    </button>
                  )}
                </div>
              </div>

              {/* Body: Statement, SPO Breakdown, Quote, & 9 Gates */}
              <div style={{ flex: 1, overflowY: 'auto', padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: '16px' }}>
                
                {/* 1. ATOMIC STATEMENT */}
                <div>
                  <div style={{ fontSize: '0.70rem', fontWeight: 800, textTransform: 'uppercase', color: '#64748B', letterSpacing: '0.04em', marginBottom: '5px' }}>
                    Atomic Statement
                  </div>
                  {editingClaimId === activeClaim.id ? (
                    <textarea
                      value={editForm.claim_text}
                      onChange={e => setEditForm(prev => ({ ...prev, claim_text: e.target.value }))}
                      rows={3}
                      style={{
                        width: '100%',
                        fontSize: '0.84rem',
                        lineHeight: 1.45,
                        padding: '8px 10px',
                        border: '1.5px solid #2563EB',
                        borderRadius: '6px',
                        outline: 'none',
                        boxSizing: 'border-box',
                        fontFamily: 'inherit'
                      }}
                    />
                  ) : (
                    <ClaimInspectorView
                      claimId={activeClaim.id}
                      rawClaimText={activeClaim.claim_text || ''}
                      evidenceSnippet={activeClaim.evidence?.[0]?.evidence_text_span || activeClaim.claim_text || ''}
                      subject={activeClaim.subject || ''}
                      predicate={activeClaim.predicate || ''}
                      object={activeClaim.object || ''}
                      modality={activeClaim.modality || 'UNSPECIFIED'}
                      claimType={activeClaim.claim_type || 'General'}
                      status={activeClaim.status || 'candidate'}
                      reviewState={
                        (activeClaim.status || '').toLowerCase() === 'verified'
                          ? 'Approved'
                          : (activeClaim.status || '').toLowerCase() === 'rejected'
                            ? 'Rejected'
                            : 'Pending review'
                      }
                      documentTitle={docMap?.[activeClaim.document_version_id]?.title || docMap?.[activeClaim.document_id]?.title || ''}
                      page={activeClaim.evidence?.[0]?.locator?.page || null}
                      section={activeClaim.evidence?.[0]?.locator?.section || ''}
                      trustPercent={
                        activeClaim.trust_scores?.[0]?.overall_score != null
                          ? Math.round(Number(activeClaim.trust_scores[0].overall_score) * 100)
                          : null
                      }
                      onCopyFeedback={(msg) => showToast?.(msg)}
                    />
                  )}
                </div>

                {/* 2. NORMALIZED TRIPLE (SPO) */}
                <div>
                  <div style={{ fontSize: '0.70rem', fontWeight: 800, textTransform: 'uppercase', color: '#64748B', letterSpacing: '0.04em', marginBottom: '6px' }}>
                    Normalized Logical Triple (Subject • Predicate • Object)
                  </div>
                  {editingClaimId === activeClaim.id ? (
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1.5fr', gap: '8px' }}>
                      <div>
                        <label style={{ fontSize: '0.68rem', fontWeight: 700, color: '#475569', display: 'block', marginBottom: '3px' }}>Subject</label>
                        <input
                          type="text"
                          value={editForm.subject}
                          onChange={e => setEditForm(prev => ({ ...prev, subject: e.target.value }))}
                          style={{ width: '100%', padding: '4px 8px', fontSize: '0.76rem', border: '1px solid #CBD5E1', borderRadius: '4px', boxSizing: 'border-box' }}
                        />
                      </div>
                      <div>
                        <label style={{ fontSize: '0.68rem', fontWeight: 700, color: '#475569', display: 'block', marginBottom: '3px' }}>Predicate</label>
                        <input
                          type="text"
                          value={editForm.predicate}
                          onChange={e => setEditForm(prev => ({ ...prev, predicate: e.target.value }))}
                          style={{ width: '100%', padding: '4px 8px', fontSize: '0.76rem', border: '1px solid #CBD5E1', borderRadius: '4px', boxSizing: 'border-box' }}
                        />
                      </div>
                      <div>
                        <label style={{ fontSize: '0.68rem', fontWeight: 700, color: '#475569', display: 'block', marginBottom: '3px' }}>Object / Target</label>
                        <input
                          type="text"
                          value={editForm.object}
                          onChange={e => setEditForm(prev => ({ ...prev, object: e.target.value }))}
                          style={{ width: '100%', padding: '4px 8px', fontSize: '0.76rem', border: '1px solid #CBD5E1', borderRadius: '4px', boxSizing: 'border-box' }}
                        />
                      </div>
                    </div>
                  ) : (
                    <div style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '8px',
                      flexWrap: 'wrap',
                      background: '#F1F5F9',
                      padding: '8px 12px',
                      borderRadius: '6px',
                      fontSize: '0.76rem'
                    }}>
                      <span style={{ fontWeight: 800, color: '#1D4ED8', background: '#DBEAFE', padding: '2px 8px', borderRadius: '4px' }}>
                        Subject: {activeClaim.subject || 'N/A'}
                      </span>
                      <span style={{ color: '#94A3B8', fontWeight: 700 }}>➔</span>
                      <span style={{ fontWeight: 800, color: '#7C3AED', background: '#EDE9FE', padding: '2px 8px', borderRadius: '4px' }}>
                        Predicate: {activeClaim.predicate || 'asserts'}
                      </span>
                      <span style={{ color: '#94A3B8', fontWeight: 700 }}>➔</span>
                      <span style={{ fontWeight: 700, color: '#0F172A', background: '#E2E8F0', padding: '2px 8px', borderRadius: '4px' }}>
                        Object: {activeClaim.object || '—'}
                      </span>
                    </div>
                  )}
                </div>

                {/* 3. EXACT SOURCE QUOTE & CITATION */}
                {activeClaim.evidence?.quote && (
                  <div>
                    <div style={{ fontSize: '0.70rem', fontWeight: 800, textTransform: 'uppercase', color: '#64748B', letterSpacing: '0.04em', marginBottom: '5px' }}>
                      Verifiable Evidence Span (Source Quote)
                    </div>
                    <div style={{
                      fontSize: '0.78rem',
                      fontStyle: 'italic',
                      color: '#475569',
                      lineHeight: 1.5,
                      background: '#FAF8F5',
                      padding: '10px 14px',
                      borderRadius: '8px',
                      border: '1px solid #E2E8F0',
                      borderLeft: '3px solid #2563EB'
                    }}>
                      "{activeClaim.evidence.quote}"
                    </div>
                  </div>
                )}

                {/* 4. 9-GATE COMPLIANCE VERIFICATION CHECKLIST */}
                <div>
                  <div style={{ fontSize: '0.70rem', fontWeight: 800, textTransform: 'uppercase', color: '#64748B', letterSpacing: '0.04em', marginBottom: '8px' }}>
                    Universal 9-Gate Verification Matrix
                  </div>
                  <div style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                    gap: '6px'
                  }}>
                    {[
                      { key: 'evidence_exists', label: 'Evidence Grounded' },
                      { key: 'clause_entails_claim', label: 'Clause Entails Claim' },
                      { key: 'subject_valid', label: 'Subject Valid' },
                      { key: 'predicate_valid', label: 'Predicate Valid' },
                      { key: 'is_atomic', label: 'Atomic Fact' },
                      { key: 'duplicate_valid', label: 'Not Duplicate' },
                      { key: 'clean_prose', label: 'Clean Prose Standard' }
                    ].map(gate => {
                      const isPassed = activeClaim.gates?.[gate.key] !== false;
                      return (
                        <div
                          key={gate.key}
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            gap: '6px',
                            padding: '5px 8px',
                            borderRadius: '5px',
                            background: isPassed ? '#F0FDF4' : '#FEF2F2',
                            border: `1px solid ${isPassed ? '#BBF7D0' : '#FECACA'}`,
                            fontSize: '0.70rem',
                            fontWeight: 600,
                            color: isPassed ? '#166534' : '#DC2626'
                          }}
                        >
                          {isPassed ? <Check size={11} style={{ color: '#16A34A' }} /> : <X size={11} style={{ color: '#DC2626' }} />}
                          <span>{gate.label}</span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>

              {/* ── ACTION FOOTER: APPROVE, EDIT, REJECT ── */}
              <div style={{
                padding: '12px 18px',
                borderTop: '1px solid #E2E8F0',
                background: '#FAF8F5',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: '10px'
              }}>
                {editingClaimId === activeClaim.id ? (
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginLeft: 'auto' }}>
                    <button
                      type="button"
                      disabled={actionLoading}
                      onClick={() => setEditingClaimId(null)}
                      style={{
                        padding: '6px 14px',
                        fontSize: '0.76rem',
                        fontWeight: 600,
                        background: '#FFFFFF',
                        border: '1px solid #CBD5E1',
                        borderRadius: '6px',
                        cursor: 'pointer',
                        color: '#475569'
                      }}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      disabled={actionLoading}
                      onClick={() => handleReviewAction(activeClaim.id, 'edit')}
                      style={{
                        padding: '6px 16px',
                        fontSize: '0.76rem',
                        fontWeight: 700,
                        background: '#2563EB',
                        color: '#FFFFFF',
                        border: 'none',
                        borderRadius: '6px',
                        cursor: actionLoading ? 'not-allowed' : 'pointer',
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '5px'
                      }}
                    >
                      <CheckCircle2 size={13} />
                      <span>{actionLoading ? 'Saving...' : 'Save & Certify'}</span>
                    </button>
                  </div>
                ) : (
                  <>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      {/* 1. APPROVE & CERTIFY */}
                      <button
                        type="button"
                        disabled={actionLoading}
                        onClick={() => handleReviewAction(activeClaim.id, 'approve')}
                        style={{
                          padding: '6px 16px',
                          fontSize: '0.76rem',
                          fontWeight: 700,
                          background: '#16A34A',
                          color: '#FFFFFF',
                          border: 'none',
                          borderRadius: '6px',
                          cursor: actionLoading ? 'not-allowed' : 'pointer',
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '5px',
                          boxShadow: '0 1px 3px rgba(22, 163, 74, 0.25)'
                        }}
                        title="Promote this candidate claim to verified production standard"
                      >
                        <CheckCircle2 size={13} />
                        <span>{actionLoading ? 'Certifying...' : '✓ Approve & Certify'}</span>
                      </button>

                      {/* 2. EDIT & CERTIFY */}
                      <button
                        type="button"
                        onClick={() => {
                          setEditingClaimId(activeClaim.id);
                          setEditForm({
                            claim_text: activeClaim.claim_text || '',
                            subject: activeClaim.subject || '',
                            predicate: activeClaim.predicate || '',
                            object: activeClaim.object || ''
                          });
                        }}
                        style={{
                          padding: '6px 14px',
                          fontSize: '0.76rem',
                          fontWeight: 600,
                          background: '#FFFFFF',
                          border: '1px solid #CBD5E1',
                          borderRadius: '6px',
                          color: '#1E293B',
                          cursor: 'pointer',
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '5px'
                        }}
                        title="Edit statement, subject, or predicate before certifying"
                      >
                        <Edit3 size={12} style={{ color: '#2563EB' }} />
                        <span>Edit Statement</span>
                      </button>
                    </div>

                    {/* 3. REJECT */}
                    <button
                      type="button"
                      disabled={actionLoading}
                      onClick={() => handleReviewAction(activeClaim.id, 'reject')}
                      style={{
                        padding: '6px 14px',
                        fontSize: '0.76rem',
                        fontWeight: 600,
                        background: '#FEF2F2',
                        border: '1px solid #FECACA',
                        borderRadius: '6px',
                        color: '#DC2626',
                        cursor: actionLoading ? 'not-allowed' : 'pointer',
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '5px',
                        marginLeft: 'auto'
                      }}
                      title="Reject this claim from policy knowledge base"
                    >
                      <Trash2 size={12} style={{ color: '#DC2626' }} />
                      <span>Reject</span>
                    </button>
                  </>
                )}
              </div>
            </>
          ) : (
            <div style={{ textAlign: 'center', padding: '60px 20px', color: '#94A3B8' }}>
              <Inbox size={32} style={{ color: '#CBD5E1', margin: '0 auto 10px auto', display: 'block' }} />
              <div style={{ fontSize: '0.84rem', fontWeight: 600, color: '#0F172A' }}>No Claim Selected</div>
              <div style={{ fontSize: '0.74rem', color: '#94A3B8', marginTop: '4px' }}>Select a candidate claim on the left to inspect and certify.</div>
            </div>
          )}
        </div>
      </div>
            </div>
          )}
          </div>
        </div>
      </div>
    </div>
  );
}
