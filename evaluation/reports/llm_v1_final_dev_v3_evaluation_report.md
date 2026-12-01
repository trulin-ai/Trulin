# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 102
- **Answer accuracy:** 101/102 (99.0%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 56.2%
- **Evidence precision (useful):** 84.5%
- **Evidence recall:** 99.0%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.81s
- **P95 latency:** 3.25s

## Corpus Readiness
- **Ready cases:** 102
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 800
- **Claims quarantined (`rejected`):** 767

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `ms_refund_005` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['Order history'] |