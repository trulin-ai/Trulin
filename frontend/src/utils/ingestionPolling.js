/**
 * Shared Phase 2 ingestion status polling helper.
 * Polls GET /v1/documents/{documentId}/ingestion-status until READY, FAILED, QUARANTINED, or CANCELLED.
 */

export const INGESTION_STAGE_LABELS = {
  QUEUED: 'Queued…',
  PARSING: 'Parsing…',
  EXTRACTING: 'Extracting claims…',
  VALIDATING: 'Validating…',
  EMBEDDING: 'Embedding…',
  PERSISTING: 'Persisting…',
  READY: 'Ready',
  FAILED: 'Failed',
  QUARANTINED: 'Quarantined',
  CANCELLED: 'Cancelled',
};

export function formatIngestionStage(statusData) {
  if (!statusData) return 'Uploading…';
  const base = INGESTION_STAGE_LABELS[statusData.status] || statusData.status || 'Processing…';
  if (statusData.units_total > 0 && statusData.status === 'EXTRACTING') {
    return `${base} (${statusData.units_completed}/${statusData.units_total} units, ${statusData.progress_percent || 0}%)`;
  }
  if (typeof statusData.progress_percent === 'number' && statusData.progress_percent > 0 && statusData.status !== 'READY') {
    return `${base} (${statusData.progress_percent}%)`;
  }
  return base;
}

export async function pollDocumentIngestionStatus(
  documentId,
  { token = null, onProgress = null, intervalMs = 1000, timeoutMs = 1800000 } = {}
) {
  const headers = {};
  if (token) headers['Authorization'] = `Bearer ${token}`;

  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const res = await fetch(`/v1/documents/${documentId}/ingestion-status`, { headers });
    if (!res.ok) {
      throw new Error(`Failed to fetch ingestion status (${res.status})`);
    }
    const statusData = await res.json();
    onProgress?.(statusData);

    if (statusData.status === 'READY') {
      return statusData;
    }
    if (statusData.status === 'FAILED' || statusData.status === 'QUARANTINED' || statusData.status === 'CANCELLED') {
      return statusData;
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  throw new Error('Ingestion polling timed out');
}
