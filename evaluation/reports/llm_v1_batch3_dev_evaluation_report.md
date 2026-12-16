# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 92
- **Answer accuracy:** 88/92 (95.7%)
- **False answers:** 3
- **False abstentions:** 0
- **Evidence precision (strict):** 63.6%
- **Evidence precision (useful):** 85.1%
- **Evidence recall:** 95.7%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.22s
- **P95 latency:** 2.55s

## Corpus Readiness
- **Ready cases:** 92
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 795
- **Claims quarantined (`rejected`):** 760

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `ms_contract_neg_002` | Negative / out-of-corpus | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |
| `ms_contract_trap_001` | Cross-domain trap | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (PARTIAL) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |
| `ms_hr_priv_003` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['internal, reference purposes'] |
| `ms_hr_trap_001` | Cross-domain trap | ABSTAINED | ANSWERED | `relevance_gate_false_positive` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (VERIFIED) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |