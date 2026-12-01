# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 17
- **Answer accuracy:** 16/17 (94.1%)
- **False answers:** 1
- **False abstentions:** 0
- **Evidence precision (strict):** 66.7%
- **Evidence precision (useful):** 88.2%
- **Evidence recall:** 94.1%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 1.31s
- **P95 latency:** 1.5s

## Corpus Readiness
- **Ready cases:** 17
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 167
- **Claims quarantined (`rejected`):** 85

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `heldout_trap_005` | Cross-domain trap | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (VERIFIED) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |