# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 37
- **Answer accuracy:** 33/37 (89.2%)
- **False answers:** 0
- **False abstentions:** 1
- **Evidence precision (strict):** 69.3%
- **Evidence precision (useful):** 85.5%
- **Evidence recall:** 91.9%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 3.48s
- **P95 latency:** 3.19s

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
| `heldout_pos_011` | Conditional | ANSWERED | UNKNOWN | `other` | status_mismatch: expected=ANSWERED, actual=UNKNOWN (EVALUATED) | missing_required_facts: ['Portugal', 'Turkey'] |
| `heldout_pos_022` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['any number of copies'] |
| `heldout_pos_023` | Direct lookup | ANSWERED | UNKNOWN | `timeout_error` | execution_error: TimeoutError: case exceeded 30s | status_mismatch: expected=ANSWERED, actual=UNKNOWN (None) | missing_required_facts: ['unselect'] | latency_exceeded: 30000.0ms > 15000.0ms |