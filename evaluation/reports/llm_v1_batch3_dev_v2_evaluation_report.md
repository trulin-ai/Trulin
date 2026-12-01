# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 92
- **Answer accuracy:** 91/92 (98.9%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 66.8%
- **Evidence precision (useful):** 88.4%
- **Evidence recall:** 98.9%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.35s
- **P95 latency:** 2.95s

## Corpus Readiness
- **Ready cases:** 92
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 795
- **Claims quarantined (`rejected`):** 760

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `ms_hr_priv_003` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['internal, reference purposes'] |