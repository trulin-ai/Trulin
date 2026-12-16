# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 102
- **Answer accuracy:** 100/102 (98.0%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 67.2%
- **Evidence precision (useful):** 89.5%
- **Evidence recall:** 98.0%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.72s
- **P95 latency:** 3.08s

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
| `ms_hr_priv_003` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['internal, reference purposes'] |