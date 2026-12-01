# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`

## Agent Performance (Ready Cases)
- **Cases:** 102
- **Answer accuracy:** 99/102 (97.1%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 54.4%
- **Evidence precision (useful):** 76.6%
- **Evidence recall:** 97.1%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.42s
- **P95 latency:** 2.83s

## Corpus Readiness
- **Ready cases:** 102
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 800
- **Claims quarantined (`rejected`):** 767

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `ms_contract_ea_011` | Conditional | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['Product Terms'] |
| `ms_contract_mpa_001` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['continuous basis'] |
| `ms_hr_scoc_001` | Direct lookup | ANSWERED | ANSWERED | `selection_miss` | missing_required_claims: ['86cb2bbc-4e55-5293-999f-c47c2959cc53'] | missing_required_facts: ['affect your ability to do business with Microsoft'] |