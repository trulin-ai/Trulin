# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 102
- **Answer accuracy:** 98/102 (96.1%)
- **False answers:** 2
- **False abstentions:** 0
- **Evidence precision (strict):** 65.2%
- **Evidence precision (useful):** 87.6%
- **Evidence recall:** 96.1%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 1.37s
- **P95 latency:** 1.51s

## Corpus Readiness
- **Ready cases:** 102
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 800
- **Claims quarantined (`rejected`):** 767

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `ms_gsa_004` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['data protection supervisory authority'] |
| `ms_gsa_neg_001` | Negative / out-of-corpus | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |
| `ms_gsa_trap_001` | Cross-domain trap | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |
| `ms_hr_priv_003` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['internal, reference purposes'] |