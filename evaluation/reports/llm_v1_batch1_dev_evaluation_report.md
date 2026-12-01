# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 41
- **Answer accuracy:** 39/41 (95.1%)
- **False answers:** 2
- **False abstentions:** 0
- **Evidence precision (strict):** 56.5%
- **Evidence precision (useful):** 82.1%
- **Evidence recall:** 95.1%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 1.44s
- **P95 latency:** 1.52s

## Corpus Readiness
- **Ready cases:** 41
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 167
- **Claims quarantined (`rejected`):** 85

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `entra_neg_006` | Negative / out-of-corpus | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (VERIFIED) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |
| `entra_trap_005` | Cross-domain trap | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |