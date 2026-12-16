# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 25
- **Answer accuracy:** 24/25 (96.0%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 72.5%
- **Evidence precision (useful):** 89.8%
- **Evidence recall:** 100.0%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 1.77s
- **P95 latency:** 1.99s

## Corpus Readiness
- **Ready cases:** 25
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 197
- **Claims quarantined (`rejected`):** 167

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `heldout_pos_011` | Conditional | ANSWERED | UNKNOWN | `other` | status_mismatch: expected=ANSWERED, actual=UNKNOWN (EVALUATED) | missing_required_facts: ['Portugal', 'Turkey'] |