# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 66
- **Answer accuracy:** 65/66 (98.5%)
- **False answers:** 1
- **False abstentions:** 0
- **Evidence precision (strict):** 61.6%
- **Evidence precision (useful):** 84.8%
- **Evidence recall:** 98.5%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 1.68s
- **P95 latency:** 1.92s

## Corpus Readiness
- **Ready cases:** 66
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 197
- **Claims quarantined (`rejected`):** 167

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `entra_neg_001` | Negative / absent | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (VERIFIED) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |