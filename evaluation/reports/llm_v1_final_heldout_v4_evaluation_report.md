# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 37
- **Answer accuracy:** 35/37 (94.6%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 56.3%
- **Evidence precision (useful):** 77.9%
- **Evidence recall:** 94.6%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 3.09s
- **P95 latency:** 2.7s

## Corpus Readiness
- **Ready cases:** 37
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 800
- **Claims quarantined (`rejected`):** 767

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `heldout_pos_001` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['verify', 'suspend'] |
| `heldout_pos_023` | Direct lookup | ANSWERED | ERROR_TIMEOUT | `timeout_error` | execution_error: TimeoutError: case exceeded 30s | status_mismatch: expected=ANSWERED, actual=ERROR_TIMEOUT (ERROR_TIMEOUT) | missing_required_facts: ['unselect'] | latency_exceeded: 30000.0ms > 15000.0ms |