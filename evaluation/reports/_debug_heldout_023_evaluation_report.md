# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v2_taxonomy`

## Agent Performance (Ready Cases)
- **Cases:** 1
- **Answer accuracy:** 0/1 (0.0%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 0.0%
- **Evidence precision (useful):** 0.0%
- **Evidence recall:** 0.0%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 0.0s
- **P95 latency:** 0.0s

## Corpus Readiness
- **Ready cases:** 1
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 724
- **Claims quarantined (`rejected`):** 748

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `heldout_pos_023` | Direct lookup | ANSWERED | ERROR_PROVIDER | `execution_error` | execution_error: NameError: name 'asyncio' is not defined | status_mismatch: expected=ANSWERED, actual=ERROR_PROVIDER (ERROR_PROVIDER) | missing_required_facts: ['unselect'] |