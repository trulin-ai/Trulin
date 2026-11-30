# LLM-v1 Retrieval & Gate Diagnostic Report

- **Corpus version:** `microsoft_llm_v1`
- **Organization ID:** `e7a10000-0000-4000-8000-000000000010`
- **Cases evaluated:** `22`
- **Answer accuracy:** `13/22` (`59.1%`)
- **False answers:** `0`
- **Citation accuracy:** `100.0%`
- **False abstentions (`retrieval_miss`):** `8`
- **Timeouts:** `1` (`ms_dpa_002` exceeded 30s on both attempts)

## Root-Cause Classification of Remaining Failures
| Case ID | Claim in DB | DB Status | Embeddings Present | Root Cause |
|---|---|---|---|---|
| `ms_contract_001` | Yes (`51d1217c-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` (no vector embedding; lexical fallback missed) |
| `ms_dpa_003` | Yes (`a9b3d5db-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` |
| `ms_dpa_005` | Yes (`c0198c03-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` |
| `ms_dpa_007` | Yes (`0e08e70f-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` |
| `ms_dpa_008` | Yes (`dbba85a0-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` |
| `entra_ca_001` | Yes (`58dfe842-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` |
| `entra_priv_005` | Yes (`8ccc38d1-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` (fragment clarification resolved; now reaches retrieval) |
| `ms_hr_scoc_001` | Yes (`86cb2bbc-...`) | `verified` | No (`0/71` in Org 2) | `retrieval_ranking_miss` |
| `ms_dpa_002` | Yes (`91671398-...`) | `verified` | No (`0/71` in Org 2) | `timeout_error` (>30s on action-eval path) |
