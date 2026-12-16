# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 66
- **Answer accuracy:** 60/66 (90.9%)
- **False answers:** 4
- **False abstentions:** 2
- **Evidence precision (strict):** 54.0%
- **Evidence precision (useful):** 77.3%
- **Evidence recall:** 90.9%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 1.65s
- **P95 latency:** 1.85s

## Corpus Readiness
- **Ready cases:** 66
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 197
- **Claims quarantined (`rejected`):** 167

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `entra_tech_001` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) |
| `entra_tech_004` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) |
| `ms_inv_neg_001` | Negative / out-of-corpus | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED | forbidden_facts_present: ['2%'] |
| `ms_inv_trap_001` | Cross-domain trap | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |
| `ms_refund_neg_001` | Negative / out-of-corpus | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |
| `ms_refund_trap_001` | Cross-domain trap | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |