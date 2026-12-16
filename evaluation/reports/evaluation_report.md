# Evaluation: Microsoft Validation Corpus
- **Corpus version:** `2026-11-30`
- **Cases:** 60
- **Answer accuracy:** 22/60 (36.7%)
- **False answers:** 0
- **False abstentions:** 36
- **Evidence precision:** 65.5%
- **Evidence recall:** 75.0%
- **Citation accuracy:** 100.0%
- **Condition recall:** 45.5%
- **Conflict accuracy:** 100.0%
- **Average latency:** 2.56s
- **P95 latency:** 3.61s

> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.

## Failures

| Case ID | Category | Expected | Actual | Root Cause | Reasons |
|---|---|---|---|---|---|
| `entra_ca_002` | Conditional | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['identity-based risks'] | missing_conditions: ['risk-based'] |
| `entra_ca_003` | Cross-document | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['risk'] |
| `entra_ca_004` | Comparison | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['private apps', 'internet resources'] |
| `entra_ca_005` | Conditional | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Kerberos', 'NTLM', 'legacy'] | missing_conditions: ['legacy applications'] |
| `entra_lookup_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['User accounts', 'Privileged accounts', 'Applications', 'Devices', 'Infrastructure'] |
| `entra_lookup_002` | Scope | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) |
| `entra_lookup_003` | Procedure | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['account', 'password', 'authentication'] |
| `entra_lookup_004` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Password hash synchronization', 'Pass-through authentication', 'Federation'] |
| `entra_lookup_006` | Procedure | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Onboard', 'Microsoft Entra plugin'] |
| `entra_priv_001` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Microsoft Entra role assignments', 'Azure resource role assignments', 'access management'] |
| `entra_priv_002` | Approval / authority | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['e518539a-1c9b-5835-85be-320441072305'] | missing_required_facts: ['owner of the group', 'approve or deny'] |
| `entra_priv_003` | Comparison | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['non-privileged', 'elevated permissions', 'role assignments'] |
| `entra_priv_004` | Approval / authority | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['IAM Operations Team', 'InfoSec Architecture Team', 'InfoSec Operations Team'] |
| `entra_priv_005` | Fragment | ANSWERED | CLARIFICATION | `other` | status_mismatch: expected=ANSWERED, actual=CLARIFICATION (CLARIFICATION_NEEDED) | missing_required_claims: ['e518539a-1c9b-5835-85be-320441072305'] | missing_required_facts: ['delegate'] |
| `ms_contract_001` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['3131b4a4-be9c-5a21-a233-0a8e73abeba3'] | missing_required_facts: ['60 days'] |
| `ms_contract_002` | Conditional | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['f5219ffd-12e9-5e3a-9cd2-de391306b0a2'] | missing_required_facts: ['30 days'] | missing_conditions: ['curable within 30 days'] |
| `ms_contract_004` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['951498f6-9564-593c-86ca-1c2f76658334'] | missing_required_facts: ["at Microsoft's expense"] |
| `ms_contract_006` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['three years'] |
| `ms_contract_007` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['180'] |
| `ms_contract_008` | Comparison | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['API key', 'Microsoft Entra'] |
| `ms_contract_009` | Conditional | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['will not be transferred', 'canceled'] |
| `ms_contract_010` | Scope | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['300'] |
| `ms_contract_012` | Conflict | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ["can't"] |
| `ms_dpa_002` | Conditional | ANSWERED | UNKNOWN | `timeout_error` | execution_error: TimeoutError: case exceeded 30s | status_mismatch: expected=ANSWERED, actual=UNKNOWN (None) | missing_required_claims: ['86d9e7ce-cfba-5eac-8e6b-e851c09f4f2a'] | missing_required_facts: ['terminate'] | missing_conditions: ['does not approve of a new Subprocessor'] | latency_exceeded: 30000.0ms > 15000.0ms |
| `ms_dpa_003` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['5ba24c9f-b3b6-5568-a28b-c7befc6a90d8'] |
| `ms_dpa_004` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['ba4e6f72-7d6a-5fe0-ab3c-37f8a71f7c96'] | missing_required_facts: ['Customer is responsible'] |
| `ms_dpa_005` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['66a19a3f-17d9-5fbe-941e-6d1ebe17254f'] | missing_required_facts: ['access', 'delete'] |
| `ms_dpa_006` | Cross-document | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['supersede'] |
| `ms_dpa_007` | Conditional | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_conditions: ['higher risk', 'published Microsoft subprocessor list'] |
| `ms_hr_002` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['c99d3642-73cd-5e1f-b1a8-f3387d3d3a1f'] | missing_required_facts: ['delete or destroy'] |
| `ms_hr_004` | Procedure | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['30 days', 'trained annually'] |
| `ms_hr_005` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Accessibility', 'Digital Safety', 'Responsible AI', 'Labor Rights', 'Responsible Sourcing'] |
| `ms_inv_001` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['969bf04c-f08e-5c2a-a1fc-964889c8066a'] | missing_required_facts: ['license price', 'number of licenses'] |
| `ms_inv_002` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['e694cc22-859b-58bd-9eb2-fc1b4be310ba'] | missing_required_facts: ["can't be refunded"] |
| `ms_inv_003` | Comparison | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['Account Administrator', 'Enterprise Administrator', 'Invoice manager'] |
| `ms_inv_004` | Direct lookup | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ["don't provide payment receipts"] |
| `ms_refund_002` | Direct lookup | ANSWERED | ABSTAINED | `retrieval_miss` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_claims: ['2707991e-52c9-5e7a-83d1-2c81708b4a0e'] | missing_required_facts: ['not responsible'] |
| `ms_refund_003` | Conditional | ANSWERED | ABSTAINED | `claim_not_extracted` | status_mismatch: expected=ANSWERED, actual=ABSTAINED (NO_VERIFIED_RULE) | missing_required_facts: ['two hours', 'Full'] | missing_conditions: ['less than a total of two hours', 'privacy settings are set to Full'] |