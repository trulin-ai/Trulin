# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `microsoft_llm_v1`
- **Cases:** 27
- **Answer accuracy:** 5/27 (18.5%)
- **False answers:** 0
- **False abstentions:** 20
- **Evidence precision:** 55.6%
- **Evidence recall:** 55.6%
- **Citation accuracy:** 100.0%
- **Condition recall:** 0.0%
- **Conflict accuracy:** 100.0%
- **Average latency:** 0.36s
- **P95 latency:** 0.72s

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `entra_ca_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['d288d6bc-a339-51d6-b641-8d290447ad4c'] | missing_required_facts: ['device-based Conditional Access', 'access to resources'] |
| `entra_lookup_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['User accounts', 'Privileged accounts', 'Applications', 'Devices', 'Infrastructure'] |
| `entra_lookup_002` | Scope | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['hybrid', 'cloud'] |
| `entra_lookup_003` | Procedure | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['account', 'password', 'authentication'] |
| `entra_lookup_004` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Password hash synchronization', 'Pass-through authentication', 'Federation'] |
| `entra_priv_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Microsoft Entra role assignments', 'Azure resource role assignments', 'access management'] |
| `entra_priv_002` | Approval / authority | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['e518539a-1c9b-5835-85be-320441072305'] | missing_required_facts: ['owner of the group', 'approve or deny', 'delegate'] |
| `entra_priv_003` | Comparison | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['non-privileged', 'elevated permissions', 'role assignments'] |
| `entra_priv_005` | Fragment | ANSWERED | CLARIFICATION | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=CLARIFICATION (CLARIFICATION_NEEDED) | missing_required_claims: ['e518539a-1c9b-5835-85be-320441072305'] | missing_required_facts: ['delegate'] |
| `ms_contract_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['3131b4a4-be9c-5a21-a233-0a8e73abeba3'] | missing_required_facts: ['60 days', 'written notice'] |
| `ms_contract_002` | Conditional | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['f5219ffd-12e9-5e3a-9cd2-de391306b0a2'] | missing_required_facts: ['30 days'] | missing_conditions: ['curable within 30 days'] |
| `ms_contract_003` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['46e55b14-e8b7-5b83-8527-8ff2e702a339'] | missing_required_facts: ['promptly notify Microsoft'] |
| `ms_dpa_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['2df4f6e0-9ec8-5400-8244-6fa5edccf02e'] | missing_required_facts: ['Microsoft is responsible', 'Subprocessors'] |
| `ms_dpa_002` | Conditional | ANSWERED | UNKNOWN | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=UNKNOWN (EVALUATED) | missing_required_claims: ['86d9e7ce-cfba-5eac-8e6b-e851c09f4f2a'] | missing_required_facts: ['terminate'] | missing_conditions: ['does not approve of a new Subprocessor'] |
| `ms_dpa_003` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['5ba24c9f-b3b6-5568-a28b-c7befc6a90d8'] | missing_required_facts: ['law enforcement', 'Microsoft'] | missing_conditions: ['compelled to disclose'] |
| `ms_dpa_004` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['ba4e6f72-7d6a-5fe0-ab3c-37f8a71f7c96'] | missing_required_facts: ['Customer is responsible', 'audit'] |
| `ms_dpa_005` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['66a19a3f-17d9-5fbe-941e-6d1ebe17254f'] | missing_required_facts: ['access', 'export', 'delete', 'EDDA'] |
| `ms_dpa_006` | Cross-document | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['DPA Terms', 'prevail', 'supersede'] |
| `ms_dpa_007` | Conditional | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['independent verification'] | missing_conditions: ['higher risk', 'published Microsoft subprocessor list'] |
| `ms_hr_004` | Procedure | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['30 days', 'SupplierWeb', 'trained annually'] |
| `ms_inv_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_persisted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['969bf04c-f08e-5c2a-a1fc-964889c8066a'] | missing_required_facts: ['license price', 'number of licenses'] |
| `ms_refund_004` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['30 days', 'first recurring billing date'] |