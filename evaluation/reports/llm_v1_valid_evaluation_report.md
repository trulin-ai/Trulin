# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`
- **Cases:** 22
- **Answer accuracy:** 13/22 (59.1%)
- **False answers:** 0
- **False abstentions:** 8
- **Evidence precision:** 28.2%
- **Evidence recall:** 59.1%
- **Citation accuracy:** 100.0%
- **Condition recall:** 50.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.28s
- **P95 latency:** 1.97s

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `ms_contract_001` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['51d1217c-70ff-59ff-b4f6-dd9141d295b1'] | missing_required_facts: ['60 days'] |
| `ms_dpa_002` | Conditional | ANSWERED | UNKNOWN | `timeout_error` | execution_error: TimeoutError: case exceeded 30s | status_mismatch: expected=ANSWERED, actual=UNKNOWN (None) | missing_required_claims: ['91671398-47cb-50fd-bd16-0fb4948ff269'] | missing_required_facts: ['terminate'] | missing_conditions: ['does not approve of a new Subprocessor'] | latency_exceeded: 30000.0ms > 15000.0ms |
| `ms_dpa_003` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['a9b3d5db-9617-5c82-9ce9-09a3c92419d9'] |
| `ms_dpa_005` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['c0198c03-89fa-5973-a893-99e4ca35a434'] | missing_required_facts: ['access', 'delete'] |
| `ms_dpa_007` | Conditional | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['0e08e70f-bc71-5527-8678-0a4cee639906'] | missing_required_facts: ['subprocessor list'] | missing_conditions: ['published Microsoft subprocessor list'] |
| `ms_dpa_008` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['dbba85a0-1e50-5646-9573-4287681e25ce'] | missing_required_facts: ['annual self-attestation', 'DPR'] |
| `entra_ca_001` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['58dfe842-3ef6-5893-9245-8a4b61c0a220'] | missing_required_facts: ['access to resources'] |
| `entra_priv_005` | Fragment | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['8ccc38d1-6e05-5619-bb19-e62ccba0e020'] |
| `ms_hr_scoc_001` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['86cb2bbc-4e55-5293-999f-c47c2959cc53'] | missing_required_facts: ['affect your ability to do business with Microsoft'] |