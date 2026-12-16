# LLM-v1 Retrieval Comparison: Lexical-Only vs. Semantic + Lexical

- **Corpus:** `microsoft_llm_v1` (`Trulin Evaluation LLM v1`, `e7a10000-0000-4000-8000-000000000010`)
- **Verified eligible claims embedded:** `71/71` (`nomic-embed-text`, `768` dims, `provider_embedding`, `0` hash fallbacks)
- **Golden suite:** `22` unchanged cases in `evaluation/golden/llm_v1/`

## Before vs. After Comparison

| Metric | Lexical-Only (`llm_v1_valid_`) | Semantic + Lexical (`llm_v1_sem_`) | Delta |
|---|---:|---:|---:|
| **Answer accuracy** | 13/22 (59.1%) | **19/22 (86.4%)** | **+27.3 pts** |
| **False abstentions** | 8 | **0** | **-8** |
| **False answers** | 0 | **2** | **+2 (regression)** |
| **Evidence recall** | 59.1% | **86.4%** | **+27.3 pts** |
| **Evidence precision** | 23.7% | **20.8%** | -2.9 pts |
| **Citation accuracy** | 100.0% | **100.0%** | 0.0 pts |
| **Condition recall** | 50.0% | **75.0%** | **+25.0 pts** |
| **Average latency** | 2.40s | **2.25s** | -0.15s |
| **P95 latency** | 2.02s | **1.76s** | -0.26s |

## Remaining Failures & Root Causes (`3/22`)

1. **`entra_neg_002` — Relevance-Gate False Positive (`False Answer`)**
   - *Question:* "How many days must pass before employees are forced to rotate their Entra passwords?"
   - *Observed:* Semantic search retrieved `7` unrelated claims mentioning `"days"` (`30`/`60`/`90` days from Enterprise Agreement termination, DPA EDDA export, and Subscription Refund Policy), and the relevance gate passed them as `VERIFIED`.
   - *Fix target:* Strengthen domain/entity overlap in the relevance gate so generic temporal matches (`days`) without subject overlap (`password`, `rotation`, `Entra`) are rejected (`NO_VERIFIED_RULE`).

2. **`entra_trap_002` — Relevance-Gate False Positive (`False Answer`)**
   - *Question:* "What are the AWS IAM root account MFA requirements?"
   - *Observed:* Semantic search retrieved `6` unrelated claims from SupplierComm, MCA, and Refund Policy sharing generic terms (`requirements`, `account`), and the relevance gate passed them as `VERIFIED`.
   - *Fix target:* Enforce out-of-domain entity mismatch (`AWS`, `IAM`, `root account`) in the relevance gate.

3. **`ms_dpa_002` — Timeout (`>30s` on both attempts)**
   - *Question:* "What can a Customer do under the DPA if they do not approve of a new Subprocessor for an Online Service or Professional Services?"
   - *Observed:* Question phrasing (`"What can a Customer do..."`) routes into `ACTION_ASSESSMENT`, which invokes a slow local `qwen2.5:7b` LLM call exceeding 30s.
   - *Fix target:* Profile/optimize `ACTION_ASSESSMENT` LLM latency or route lookup-style `"What can <actor> do if..."` questions cleanly through fast `document_qa`.
