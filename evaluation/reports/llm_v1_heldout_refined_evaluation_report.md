# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`
- **Cases:** 8
- **Answer accuracy:** 6/8 (75.0%)
- **False answers:** 0
- **False abstentions:** 0
- **Evidence precision (strict):** 58.3%
- **Evidence precision (useful):** 95.8%
- **Evidence recall:** 75.0%
- **Citation accuracy:** 100.0%
- **Condition recall:** 100.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 0.71s
- **P95 latency:** 0.97s

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `heldout_pos_003` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['not constitute a waiver'] |
| `heldout_pos_004` | Direct lookup | ANSWERED | ANSWERED | `synthesis_miss` | missing_required_facts: ['Green'] |