# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`
- **Cases:** 22
- **Answer accuracy:** 19/22 (86.4%)
- **False answers:** 2
- **False abstentions:** 0
- **Evidence precision:** 20.8%
- **Evidence recall:** 86.4%
- **Citation accuracy:** 100.0%
- **Condition recall:** 75.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.25s
- **P95 latency:** 1.76s

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `ms_dpa_002` | Conditional | ANSWERED | UNKNOWN | `timeout_error` | execution_error: TimeoutError: case exceeded 30s | status_mismatch: expected=ANSWERED, actual=UNKNOWN (None) | missing_required_claims: ['91671398-47cb-50fd-bd16-0fb4948ff269'] | missing_required_facts: ['terminate'] | missing_conditions: ['does not approve of a new Subprocessor'] | latency_exceeded: 30000.0ms > 15000.0ms |
| `entra_neg_002` | Negative / absent | ABSTAINED | ANSWERED | `synthesis_miss` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (VERIFIED) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED | forbidden_facts_present: ['90 days', '60 days', '30 days'] |
| `entra_trap_002` | Cross-domain trap | ABSTAINED | ANSWERED | `synthesis_miss` | status_mismatch: expected=ABSTAINED, actual=ANSWERED (VERIFIED) | decision_mismatch: expected=NOT_ESTABLISHED, actual=ANSWERED |