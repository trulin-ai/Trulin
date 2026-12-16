# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v2_taxonomy`

## Agent Performance (Ready Cases)
- **Cases:** 37
- **Answer accuracy:** 36/37 (97.3%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 47.3%
- **Evidence precision (useful):** 70.0%
- **Evidence recall:** 97.3%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 4.08s
- **P95 latency:** 4.57s

## Corpus Readiness
- **Ready cases:** 37
- **Blocked by corpus preparation:** 0
- **Claims pending review (`candidate`):** 720
- **Claims quarantined (`rejected`):** 752

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `heldout_pos_001` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['suspend'] |