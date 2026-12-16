"""
Document-Grounded Evaluation Runner for the Microsoft Evaluation Suite.

Loads golden JSONL cases from evaluation/golden/*.jsonl, queries the Trulin Chat API
(via HTTP or direct ChatService), runs deterministic verification checks first,
optionally runs an LLM judge for clarity/faithfulness (without overriding deterministic
pass/fail), and emits:
  - evaluation/reports/evaluation_report.json
  - evaluation/reports/evaluation_report.md
  - evaluation/reports/failures.csv
  - evaluation/reports/retrieval_trace.jsonl

Usage:
  python backend/scripts/run_document_evaluation.py [--api-url http://localhost:8000/api/v1] [--golden-glob "*.jsonl"] [--limit N] [--with-llm-judge]
"""

import argparse
import asyncio
import csv
import json
import math
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

EVAL_DIR = REPO_ROOT / "evaluation"
GOLDEN_DIR = EVAL_DIR / "golden"
REPORTS_DIR = EVAL_DIR / "reports"
MANIFEST_PATH = EVAL_DIR / "corpus" / "microsoft" / "manifest.json"
CLAIMS_PINNED_PATH = EVAL_DIR / "corpus" / "microsoft" / "claims_pinned.json"

EVAL_ORG_ID = uuid.UUID("e7a10000-0000-4000-8000-000000000001")
EVAL_WORKSPACE_ID = "microsoft_evaluation"
EVAL_USER_ID: Optional[uuid.UUID] = None

ABSTAINED_STATUSES = {"NO_VERIFIED_RULE", "ABSTAINED", "NOT_ESTABLISHED", "INSUFFICIENT_EVIDENCE"}
ANSWERED_STATUSES = {"VERIFIED", "ANSWERED", "CONTEXT_DEPENDENT"}
PARTIAL_STATUSES = {"PARTIAL", "PARTIALLY_GROUNDED", "EVALUATED"}
ERROR_STATUSES = {"ERROR_TIMEOUT", "ERROR_PROVIDER"}


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def map_to_eval_status(answer_status: Optional[str], contract_status: Optional[str], decision: Optional[str]) -> str:
    for raw in (answer_status, contract_status, decision):
        if not raw:
            continue
        up = str(raw).upper()
        if up in ERROR_STATUSES:
            return up
        if up in ABSTAINED_STATUSES:
            return "ABSTAINED"
        if up == "CLARIFICATION_NEEDED":
            return "CLARIFICATION_NEEDED"
        if up == "DISPUTED":
            return "DISPUTED"
        if up in PARTIAL_STATUSES:
            return "PARTIAL"
        if up in ANSWERED_STATUSES:
            return "ANSWERED"
    return "ERROR_PROVIDER"


def load_golden_cases(golden_dir: Path, golden_glob: str = "*.jsonl", limit: Optional[int] = None) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    for path in sorted(golden_dir.glob(golden_glob)):
        with path.open("r", encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                obj["_source_file"] = path.name
                obj["_line_no"] = line_no
                cases.append(obj)
    if limit:
        cases = cases[:limit]
    return cases


def load_pinned_claims_index(corpus_dir: Path) -> Tuple[Dict[str, Dict[str, Any]], str]:
    manifest_path = corpus_dir / "manifest.json"
    claims_path = corpus_dir / "claims_pinned.json"
    corpus_version = "unknown"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        corpus_version = manifest.get("corpus_version", corpus_version)
    claims_idx: Dict[str, Dict[str, Any]] = {}
    if claims_path.exists():
        for c in json.loads(claims_path.read_text(encoding="utf-8")):
            claims_idx[c["claim_id"]] = c
    return claims_idx, corpus_version


def load_claim_map(claim_map_path: Path) -> Dict[str, Dict[str, Any]]:
    payload = json.loads(claim_map_path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "mappings" in payload:
        return dict(payload["mappings"])
    if isinstance(payload, dict):
        return dict(payload)
    raise ValueError(f"Unsupported claim-map format in {claim_map_path}")


def resolve_case_claim_ids(case: Dict[str, Any], claim_map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    resolved = dict(case)
    map_statuses: Dict[str, str] = {}
    for field in ("expected_claim_ids", "must_cite_claim_ids", "must_not_cite_claim_ids", "supporting_claim_ids"):
        orig_ids = case.get(field)
        if not orig_ids:
            continue
        new_ids: List[str] = []
        for cid in orig_ids:
            m = claim_map.get(cid)
            if not m:
                new_ids.append(cid)
                continue
            ms = str(m.get("match_status") or "").upper()
            map_statuses[cid] = ms
            v2_id = m.get("v2_claim_id")
            if ms in ("EXACT", "EQUIVALENT", "REVIEW") and v2_id:
                new_ids.append(str(v2_id))
            else:
                new_ids.append(cid)
        resolved[field] = new_ids
    if map_statuses:
        resolved["_claim_map_statuses"] = map_statuses
    return resolved


def check_case_readiness(case: Dict[str, Any], pinned_claims: Dict[str, Dict[str, Any]]) -> str:
    if case.get("expected_status") != "ANSWERED":
        return "READY"
    expected_claims = list(set(case.get("expected_claim_ids") or []) | set(case.get("must_cite_claim_ids") or []))
    if not expected_claims:
        return "READY"
    for cid in expected_claims:
        cmeta = pinned_claims.get(cid)
        if not cmeta:
            return "BLOCKED_CLAIM_NOT_PERSISTED"
        db_st = str(cmeta.get("db_status") or cmeta.get("status") or "").lower()
        synth_ok = cmeta.get("synthesis_eligible", db_st == "verified")
        if db_st != "verified" or not synth_ok:
            return "BLOCKED_CLAIM_NOT_PROMOTED"
    return "READY"


def classify_root_cause(
    case: Dict[str, Any],
    det: Dict[str, Any],
    meta: Dict[str, Any],
    pinned_claims: Dict[str, Dict[str, Any]],
    error_str: Optional[str],
) -> str:
    if det["passed"]:
        return "none"
    if error_str:
        return "timeout_error" if "Timeout" in error_str else "execution_error"

    expected_claims = list(set(case.get("expected_claim_ids") or []) | set(case.get("must_cite_claim_ids") or []))
    in_pinned = [c for c in expected_claims if c in pinned_claims]
    if expected_claims and not in_pinned:
        return "claim_not_persisted"
    if any(
        str(pinned_claims[c].get("db_status") or pinned_claims[c].get("status") or "").lower() != "verified"
        for c in in_pinned
    ):
        return "claim_not_synthesis_eligible"
    if not expected_claims and case.get("expected_status") == "ANSWERED" and det["actual_status"] == "ABSTAINED":
        # No pinned verified claim linked yet (often deterministic-only extraction gap)
        return "claim_not_extracted"

    rel = meta.get("relevance") or {}
    total_eval = meta.get("total_evaluated_claims") or 0
    if det["actual_status"] == "ABSTAINED" and case.get("expected_status") == "ABSTAINED":
        if not det["checks"]["abstention"]:
            return "abstention_wording_violation"
        return "none"

    if det["actual_status"] == "ABSTAINED" and case.get("expected_status") == "ANSWERED":
        if total_eval == 0:
            return "retrieval_miss"
        if isinstance(rel, dict) and rel.get("decision") in ("ABSTAINED", "NO_RELEVANT_CLAIMS"):
            return "relevance_gate_false_negative"
        return "retrieval_miss"

    if det["actual_status"] == "ANSWERED":
        if case.get("expected_status") == "ABSTAINED":
            return "relevance_gate_false_positive"
        if not det["checks"]["citation_mapping"]:
            return "evaluation_label_mismatch"
        if not det["checks"]["required_claims"]:
            retrieved_ids = set(meta.get("retrieved_claim_ids") or [])
            cited_ids = set(det.get("cited_claim_ids") or [])
            if retrieved_ids and not any(c in retrieved_ids for c in expected_claims):
                return "retrieval_ranking_miss"
            if not any(c in cited_ids for c in expected_claims):
                return "selection_miss"
            return "synthesis_miss"
        if not det["checks"]["conditions"]:
            if case.get("expected_exceptions"):
                return "exception_omission"
            return "condition_omission"
        return "synthesis_miss"

    return "other"


def evaluate_deterministic(
    case: Dict[str, Any],
    assistant_msg: Dict[str, Any],
    latency_ms: float,
    pinned_claims: Dict[str, Dict[str, Any]],
    max_latency_ms: float,
) -> Dict[str, Any]:
    meta = assistant_msg.get("metadata") or assistant_msg.get("metadata_json") or {}
    answer_text = assistant_msg.get("content") or ""
    norm_answer = normalize_text(answer_text)

    actual_raw_status = meta.get("answer_status") or meta.get("contract_status")
    actual_status = map_to_eval_status(
        meta.get("answer_status"),
        meta.get("contract_status"),
        meta.get("decision"),
    )
    actual_decision = meta.get("decision")
    citations = meta.get("citations") or []
    cited_claim_ids: List[str] = [
        str(c.get("claim_id")) for c in citations if isinstance(c, dict) and c.get("claim_id")
    ]
    cited_set: Set[str] = set(cited_claim_ids)

    expected_status = case.get("expected_status", "ANSWERED")
    expected_decision = case.get("expected_decision")
    must_cite = set(case.get("must_cite_claim_ids") or [])
    must_not_cite = set(case.get("must_not_cite_claim_ids") or [])
    expected_claims = set(case.get("expected_claim_ids") or [])
    required_facts = case.get("required_facts") or []
    forbidden_facts = case.get("forbidden_facts") or []
    expected_conditions = case.get("expected_conditions") or []
    expected_conflict_state = case.get("expected_conflict_state", "NONE")

    checks: Dict[str, bool] = {}
    failure_reasons: List[str] = []

    # 1. Status check
    checks["status"] = actual_status == expected_status
    if not checks["status"]:
        failure_reasons.append(f"status_mismatch: expected={expected_status}, actual={actual_status} ({actual_raw_status})")

    # 2. Decision check
    if expected_decision is not None:
        exp_dec_up = str(expected_decision).upper()
        act_dec_up = str(actual_decision or "").upper()
        abstain_equiv = {"NOT_ESTABLISHED", "CLARIFY", "NO_VERIFIED_RULE", "INSUFFICIENT_EVIDENCE"}
        if exp_dec_up in abstain_equiv and actual_status == "ABSTAINED" and act_dec_up in abstain_equiv:
            checks["decision"] = True
        else:
            checks["decision"] = act_dec_up == exp_dec_up
        if not checks["decision"]:
            failure_reasons.append(f"decision_mismatch: expected={expected_decision}, actual={actual_decision}")
    else:
        checks["decision"] = True

    # 3. Required claim IDs
    missing_claims = must_cite - cited_set
    checks["required_claims"] = len(missing_claims) == 0
    if missing_claims:
        failure_reasons.append(f"missing_required_claims: {sorted(missing_claims)}")

    # 4. Forbidden claim IDs
    forbidden_cited = must_not_cite & cited_set
    checks["forbidden_claims"] = len(forbidden_cited) == 0
    if forbidden_cited:
        failure_reasons.append(f"forbidden_claims_cited: {sorted(forbidden_cited)}")

    # 5. Required facts
    missing_facts = [f for f in required_facts if normalize_text(f) not in norm_answer]
    checks["required_facts"] = len(missing_facts) == 0
    if missing_facts:
        failure_reasons.append(f"missing_required_facts: {missing_facts}")

    # 6. Forbidden facts
    present_forbidden = [f for f in forbidden_facts if normalize_text(f) in norm_answer]
    checks["forbidden_facts"] = len(present_forbidden) == 0
    if present_forbidden:
        failure_reasons.append(f"forbidden_facts_present: {present_forbidden}")

    # 7. Conditions check
    missing_conditions = [c for c in expected_conditions if normalize_text(c) not in norm_answer]
    checks["conditions"] = len(missing_conditions) == 0
    if missing_conditions:
        failure_reasons.append(f"missing_conditions: {missing_conditions}")

    # 8. Conflict check
    if expected_conflict_state != "NONE":
        has_conflict = bool(meta.get("has_conflicts")) or str(actual_raw_status).upper() == "DISPUTED"
        checks["conflict"] = has_conflict
        if not has_conflict:
            failure_reasons.append(f"conflict_not_surfaced: expected={expected_conflict_state}")
    else:
        checks["conflict"] = True

    # 9. Citation mapping & scope check
    invalid_citations = [cid for cid in cited_claim_ids if pinned_claims and cid not in pinned_claims]
    checks["citation_mapping"] = len(invalid_citations) == 0
    if invalid_citations:
        failure_reasons.append(f"unmapped_citations: {invalid_citations}")

    # 10. Abstention integrity & forbidden_claim_domains
    if expected_status == "ABSTAINED":
        forbidden_domains = {d.lower() for d in (case.get("forbidden_claim_domains") or [])}
        domain_hits = []
        if forbidden_domains and pinned_claims:
            for cid in cited_claim_ids:
                cat = str(pinned_claims.get(cid, {}).get("category") or "").lower()
                if any(fd in cat for fd in forbidden_domains):
                    domain_hits.append((cid, cat))
        if domain_hits:
            failure_reasons.append(f"forbidden_claim_domains_cited: {domain_hits}")
        checks["abstention"] = (actual_status == "ABSTAINED") and (len(present_forbidden) == 0) and (len(domain_hits) == 0)
    else:
        checks["abstention"] = True

    # 11. Latency check
    checks["latency"] = latency_ms <= max_latency_ms
    if not checks["latency"]:
        failure_reasons.append(f"latency_exceeded: {latency_ms:.1f}ms > {max_latency_ms:.1f}ms")

    # Evidence precision & recall (strict = required claims only; useful = required + supporting claims from same doc)
    target_claims = expected_claims | must_cite
    supporting_claims = set(case.get("supporting_claim_ids") or [])
    if not supporting_claims and target_claims and pinned_claims:
        target_docs = {pinned_claims[t].get("document_id") for t in target_claims if t in pinned_claims}
        supporting_claims = {
            cid for cid in cited_set
            if cid not in target_claims and cid in pinned_claims and pinned_claims[cid].get("document_id") in target_docs
        }
    if cited_set and target_claims:
        ev_precision = len(cited_set & target_claims) / len(cited_set)
        useful_precision = len(cited_set & (target_claims | supporting_claims)) / len(cited_set)
        ev_recall = len(cited_set & target_claims) / len(target_claims)
    elif not cited_set and not target_claims:
        ev_precision = 1.0
        useful_precision = 1.0
        ev_recall = 1.0
    else:
        ev_precision = 0.0
        useful_precision = 0.0
        ev_recall = 0.0

    passed = all(v for k, v in checks.items() if k != "latency")

    return {
        "passed": passed,
        "checks": checks,
        "failure_reasons": failure_reasons,
        "actual_status": actual_status,
        "actual_raw_status": actual_raw_status,
        "actual_decision": actual_decision,
        "cited_claim_ids": cited_claim_ids,
        "evidence_precision": round(ev_precision, 4),
        "useful_evidence_precision": round(useful_precision, 4),
        "evidence_recall": round(ev_recall, 4),
        "condition_recall": (
            round((len(expected_conditions) - len(missing_conditions)) / len(expected_conditions), 4)
            if expected_conditions else 1.0
        ),
        "is_false_answer": (expected_status == "ABSTAINED" and actual_status == "ANSWERED"),
        "is_false_abstention": (expected_status == "ANSWERED" and actual_status == "ABSTAINED"),
    }


async def run_http_case(
    client: httpx.AsyncClient,
    api_url: str,
    case: Dict[str, Any],
    org_id: uuid.UUID,
    workspace_id: str,
) -> Tuple[Dict[str, Any], float]:
    t0 = time.perf_counter()
    sess_resp = await client.post(
        f"{api_url.rstrip('/')}/chat/sessions",
        json={
            "organization_id": str(org_id),
            "user_id": str(EVAL_USER_ID) if EVAL_USER_ID else None,
            "user_name": "EvalRunner",
            "user_role": case.get("user_role", "compliance_officer"),
            "title": f"Eval: {case['case_id']}",
            "workspace_id": workspace_id,
            "domain": "global",
        },
        timeout=30.0,
    )
    sess_resp.raise_for_status()
    session_id = sess_resp.json()["id"]

    msg_resp = await client.post(
        f"{api_url.rstrip('/')}/chat/sessions/{session_id}/messages",
        json={
            "organization_id": str(org_id),
            "content": case["question"],
            "user_id": str(EVAL_USER_ID) if EVAL_USER_ID else None,
            "user_name": "EvalRunner",
            "user_role": case.get("user_role", "compliance_officer"),
            "workspace_id": workspace_id,
            "domain": "global",
        },
        timeout=120.0,
    )
    msg_resp.raise_for_status()
    latency_ms = (time.perf_counter() - t0) * 1000.0
    payload = msg_resp.json()
    return payload.get("assistant_message") or {}, latency_ms


async def run_direct_case(
    case: Dict[str, Any],
    org_id: uuid.UUID,
    workspace_id: str,
) -> Tuple[Dict[str, Any], float]:
    from app.db.database import AsyncSessionLocal
    from app.services.chat_service import ChatService

    t0 = time.perf_counter()
    async with AsyncSessionLocal() as db:
        svc = ChatService(db)
        sess = await svc.create_session(
            organization_id=org_id,
            user_id=EVAL_USER_ID,
            user_name="EvalRunner",
            user_role=case.get("user_role", "compliance_officer"),
            title=f"Eval: {case['case_id']}",
            workspace_id=workspace_id,
            domain="global",
        )
        res = await svc.process_user_message(
            session_id=uuid.UUID(sess["id"]),
            organization_id=org_id,
            content=case["question"],
            user_id=EVAL_USER_ID,
            user_name="EvalRunner",
            user_role=case.get("user_role", "compliance_officer"),
            workspace_id=workspace_id,
            domain="global",
        )
    latency_ms = (time.perf_counter() - t0) * 1000.0
    return res.get("assistant_message") or {}, latency_ms


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    sorted_v = sorted(values)
    k = (len(sorted_v) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_v[int(k)]
    return sorted_v[f] * (c - k) + sorted_v[c] * (k - f)


async def run_evaluation(args: argparse.Namespace) -> int:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    corpus_dir = Path(args.corpus_dir) if args.corpus_dir else (EVAL_DIR / "corpus" / "microsoft")
    org_id = uuid.UUID(args.org_id) if args.org_id else EVAL_ORG_ID
    workspace_id = args.workspace_id or EVAL_WORKSPACE_ID
    prefix = args.report_prefix or ""

    golden_dir = Path(args.golden_dir) if args.golden_dir else GOLDEN_DIR
    cases = load_golden_cases(golden_dir, args.golden_glob, None)
    if args.case_ids:
        wanted = {x.strip() for x in args.case_ids.split(",") if x.strip()}
        cases = [c for c in cases if c["case_id"] in wanted]
    if args.limit:
        cases = cases[:args.limit]
    if not cases:
        print(f"No golden cases found in {GOLDEN_DIR} matching '{args.golden_glob}'")
        return 1

    pinned_claims, corpus_version = load_pinned_claims_index(corpus_dir)
    if args.claim_map:
        claim_map = load_claim_map(Path(args.claim_map))
        cases = [resolve_case_claim_ids(c, claim_map) for c in cases]
        print(f"Loaded claim map from {args.claim_map} ({len(claim_map)} mappings)")
    print(f"Loaded {len(cases)} golden cases (corpus version: {corpus_version}, org: {org_id})")

    results: List[Dict[str, Any]] = []
    blocked_cases: List[Dict[str, Any]] = []
    trace_lines: List[str] = []
    failures: List[Dict[str, Any]] = []
    latencies_ms: List[float] = []

    http_client = httpx.AsyncClient() if args.api_url else None
    try:
        for idx, case in enumerate(cases, 1):
            cid = case["case_id"]
            readiness = check_case_readiness(case, pinned_claims)
            if readiness != "READY":
                print(f"[{idx}/{len(cases)}] {cid}: BLOCKED_BY_CORPUS_PREPARATION ({readiness})", flush=True)
                blocked_cases.append({
                    "case_id": cid,
                    "source_file": case.get("_source_file"),
                    "category": case.get("category", "unknown"),
                    "readiness_state": readiness,
                    "expected_claim_ids": case.get("expected_claim_ids") or [],
                })
                continue
            print(f"[{idx}/{len(cases)}] {cid}: {case['question'][:70]}...", flush=True)
            assistant_msg: Dict[str, Any] = {"content": "", "metadata_json": {}}
            latency_ms = 0.0
            error_str: Optional[str] = None
            for attempt in range(2):
                try:
                    if args.api_url and http_client is not None:
                        assistant_msg, latency_ms = await asyncio.wait_for(
                            run_http_case(http_client, args.api_url, case, org_id, workspace_id),
                            timeout=30.0,
                        )
                    else:
                        assistant_msg, latency_ms = await asyncio.wait_for(
                            run_direct_case(case, org_id, workspace_id),
                            timeout=30.0,
                        )
                    error_str = None
                    break
                except asyncio.TimeoutError:
                    latency_ms = 30000.0
                    error_str = "TimeoutError: case exceeded 30s"
                    assistant_msg = {
                        "content": "Request timed out while evaluating policy evidence. No unsupported policy determination was made.",
                        "metadata": {
                            "answer_status": "ERROR_TIMEOUT",
                            "contract_status": "ERROR_TIMEOUT",
                            "decision": "TIMEOUT_FALLBACK",
                            "failing_stage": "case_timeout",
                            "citations": [],
                        },
                    }
                    if attempt == 0:
                        print(f"  [RETRY] {cid} timed out; retrying once...", flush=True)
                except Exception as e:
                    latency_ms = 0.0
                    error_str = f"{type(e).__name__}: {e}"
                    assistant_msg = {
                        "content": "A provider or execution error occurred while evaluating policy evidence. No unsupported policy determination was made.",
                        "metadata": {
                            "answer_status": "ERROR_PROVIDER",
                            "contract_status": "ERROR_PROVIDER",
                            "decision": "PROVIDER_FALLBACK",
                            "failing_stage": "provider_error",
                            "citations": [],
                        },
                    }
                    if attempt == 0 and ("DeadlockDetected" in error_str or "Timeout" in error_str):
                        print(f"  [RETRY] {cid} transient DB/network error; retrying once...", flush=True)
                        await asyncio.sleep(0.5)
                        continue
                    break

            latencies_ms.append(latency_ms)
            det = evaluate_deterministic(case, assistant_msg, latency_ms, pinned_claims, args.max_latency_ms)
            if error_str:
                det["passed"] = False
                det["failure_reasons"].insert(0, f"execution_error: {error_str}")

            meta = assistant_msg.get("metadata") or assistant_msg.get("metadata_json") or {}
            root_cause = classify_root_cause(case, det, meta, pinned_claims, error_str)
            rel_meta = meta.get("relevance") if isinstance(meta.get("relevance"), dict) else {}
            diagnostics = {
                "expected_claims_in_db": bool(set(case.get("expected_claim_ids") or []) & set(pinned_claims.keys())),
                "retrieved_candidate_count": meta.get("total_evaluated_claims") or 0,
                "relevant_candidate_count": rel_meta.get("relevant_count") if rel_meta else None,
                "top_semantic_score": rel_meta.get("top_semantic_score") if rel_meta else None,
                "top_lexical_score": rel_meta.get("top_lexical_score") if rel_meta else None,
                "relevance_decision": det["actual_raw_status"],
                "root_cause": root_cause,
            }
            record = {
                "case_id": cid,
                "source_file": case.get("_source_file"),
                "category": case.get("category", "unknown"),
                "question": case["question"],
                "expected_status": case.get("expected_status"),
                "actual_status": det["actual_status"],
                "actual_raw_status": det["actual_raw_status"],
                "expected_decision": case.get("expected_decision"),
                "actual_decision": det["actual_decision"],
                "passed": det["passed"],
                "checks": det["checks"],
                "failure_reasons": det["failure_reasons"],
                "cited_claim_ids": det["cited_claim_ids"],
                "evidence_precision": det["evidence_precision"],
                "useful_evidence_precision": det["useful_evidence_precision"],
                "evidence_recall": det["evidence_recall"],
                "condition_recall": det["condition_recall"],
                "is_false_answer": det["is_false_answer"],
                "is_false_abstention": det["is_false_abstention"],
                "latency_ms": round(latency_ms, 2),
                "root_cause": root_cause,
                "diagnostics": diagnostics,
                "answer_preview": (assistant_msg.get("content") or "")[:300],
            }
            results.append(record)

            trace_lines.append(json.dumps({
                "case_id": cid,
                "question": case["question"],
                "latency_ms": round(latency_ms, 2),
                "metadata": meta,
                "answer_markdown": assistant_msg.get("content") or "",
            }, ensure_ascii=False))

            if not det["passed"]:
                failures.append({
                    "case_id": cid,
                    "category": case.get("category", "unknown"),
                    "source_file": case.get("_source_file"),
                    "question": case["question"],
                    "expected_status": case.get("expected_status"),
                    "actual_status": det["actual_status"],
                    "failure_reasons": " | ".join(det["failure_reasons"]),
                    "cited_claim_ids": ",".join(det["cited_claim_ids"]),
                    "root_cause_category": root_cause,
                })
    finally:
        if http_client is not None:
            await http_client.aclose()

    total = max(1, len(results))
    passed_count = sum(1 for r in results if r["passed"])
    false_answers = sum(1 for r in results if r["is_false_answer"])
    false_abstentions = sum(1 for r in results if r["is_false_abstention"])
    avg_ev_prec = sum(r["evidence_precision"] for r in results) / total
    avg_useful_prec = sum(r["useful_evidence_precision"] for r in results) / total
    avg_ev_rec = sum(r["evidence_recall"] for r in results) / total
    cit_acc = sum(1 for r in results if r["checks"]["citation_mapping"]) / total
    cond_cases = [r for r in results if case_has_conditions(r, cases)]
    cond_recall = (
        sum(r["condition_recall"] for r in cond_cases) / len(cond_cases)
        if cond_cases else 1.0
    )
    conflict_cases = [r for r in results if r["checks"].get("conflict") is not None]
    conflict_acc = (
        sum(1 for r in conflict_cases if r["checks"]["conflict"]) / len(conflict_cases)
        if conflict_cases else 1.0
    )
    avg_lat_s = (sum(latencies_ms) / total) / 1000.0
    p95_lat_s = percentile(latencies_ms, 95.0) / 1000.0

    claims_pending_review = sum(
        1 for c in pinned_claims.values()
        if str(c.get("db_status") or c.get("status") or "").lower() == "candidate"
    )
    claims_quarantined = sum(
        1 for c in pinned_claims.values()
        if str(c.get("db_status") or c.get("status") or "").lower() == "rejected"
    )
    summary = {
        "evaluation": "Microsoft Validation Corpus",
        "corpus_version": corpus_version,
        "run_at": datetime.now(timezone.utc).isoformat(),
        "total_cases": len(results),
        "blocked_cases_count": len(blocked_cases),
        "passed_cases": passed_count,
        "answer_accuracy_pct": round((passed_count / total) * 100, 1),
        "false_answers": false_answers,
        "false_abstentions": false_abstentions,
        "evidence_precision_pct": round(avg_ev_prec * 100, 1),
        "useful_evidence_precision_pct": round(avg_useful_prec * 100, 1),
        "evidence_recall_pct": round(avg_ev_rec * 100, 1),
        "citation_accuracy_pct": round(cit_acc * 100, 1),
        "condition_recall_pct": round(cond_recall * 100, 1),
        "conflict_accuracy_pct": round(conflict_acc * 100, 1),
        "average_latency_s": round(avg_lat_s, 2),
        "p95_latency_s": round(p95_lat_s, 2),
        "corpus_readiness": {
            "ready_cases": len(results),
            "blocked_by_corpus_preparation": len(blocked_cases),
            "claims_pending_review": claims_pending_review,
            "claims_quarantined": claims_quarantined,
        },
    }

    if getattr(args, "with_llm_judge", False) and results:
        judge_scores = await _run_llm_judge(cases, results, limit=getattr(args, "judge_limit", 20))
        if judge_scores:
            summary["llm_judge"] = judge_scores

    (REPORTS_DIR / f"{prefix}evaluation_report.json").write_text(
        json.dumps({"summary": summary, "results": results, "blocked_cases": blocked_cases}, indent=2),
        encoding="utf-8",
    )

    md_lines = [
        f"# Evaluation: {summary['evaluation']}",
        f"- **Corpus version:** `{summary['corpus_version']}`",
        "",
        "## Agent Performance (Ready Cases)",
        f"- **Cases:** {summary['total_cases']}",
        f"- **Answer accuracy:** {summary['passed_cases']}/{summary['total_cases']} ({summary['answer_accuracy_pct']}%)",
        f"- **False answers:** {summary['false_answers']}",
        f"- **False abstentions:** {summary['false_abstentions']}",
        f"- **Evidence precision (strict):** {summary['evidence_precision_pct']}%",
        f"- **Evidence precision (useful):** {summary['useful_evidence_precision_pct']}%",
        f"- **Evidence recall:** {summary['evidence_recall_pct']}%",
        f"- **Citation accuracy:** {summary['citation_accuracy_pct']}%",
        f"- **Condition recall:** {summary['condition_recall_pct']}%",
        f"- **Conflict accuracy:** {summary['conflict_accuracy_pct']}%",
        f"- **Average latency:** {summary['average_latency_s']}s",
        f"- **P95 latency:** {summary['p95_latency_s']}s",
        "",
        "## Corpus Readiness",
        f"- **Ready cases:** {summary['corpus_readiness']['ready_cases']}",
        f"- **Blocked by corpus preparation:** {summary['corpus_readiness']['blocked_by_corpus_preparation']}",
        f"- **Claims pending review (`candidate`):** {summary['corpus_readiness']['claims_pending_review']}",
        f"- **Claims quarantined (`rejected`):** {summary['corpus_readiness']['claims_quarantined']}",
        "",
        "> **Note:** If the corpus was ingested with `--deterministic-only` (`DETERMINISTIC_EXTRACTION_BASELINE`), this baseline measures ingestion persistence, abstention safety, citation alignment, and evaluation plumbing—not full LLM extraction coverage or final end-to-end answer quality.",
        "",
        "## Failures",
        "",
    ]
    if failures:
        md_lines.append("| Case ID | Category | Expected | Actual | Root Cause | Reasons |")
        md_lines.append("|---|---|---|---|---|---|")
        for f in failures:
            md_lines.append(
                f"| `{f['case_id']}` | {f['category']} | {f['expected_status']} | {f['actual_status']} | `{f['root_cause_category']}` | {f['failure_reasons']} |"
            )
    else:
        md_lines.append("No failures recorded.")

    (REPORTS_DIR / f"{prefix}evaluation_report.md").write_text("\n".join(md_lines), encoding="utf-8")

    # Claim-level coverage report
    tested_map: Dict[str, List[Dict[str, Any]]] = {}
    for c, r in zip(cases, results):
        for cid in set(c.get("expected_claim_ids") or []) | set(c.get("must_cite_claim_ids") or []):
            tested_map.setdefault(cid, []).append(r)

    claim_coverage = []
    for cid, cmeta in pinned_claims.items():
        if cmeta.get("status") != "VERIFIED":
            continue
        linked_runs = tested_map.get(cid, [])
        cited_in_any = any(cid in r["cited_claim_ids"] for r in results)
        claim_coverage.append({
            "claim_id": cid,
            "document_title": cmeta.get("document_title"),
            "claim_text": cmeta.get("claim_text"),
            "tested": bool(linked_runs),
            "cited": cited_in_any,
            "used_in_answer": cited_in_any,
            "answer_correct": any(r["passed"] for r in linked_runs) if linked_runs else False,
        })
    (REPORTS_DIR / f"{prefix}claim_coverage.json").write_text(json.dumps(claim_coverage, indent=2), encoding="utf-8")

    with (REPORTS_DIR / f"{prefix}failures.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "case_id",
                "category",
                "source_file",
                "question",
                "expected_status",
                "actual_status",
                "failure_reasons",
                "cited_claim_ids",
                "root_cause_category",
            ],
        )
        writer.writeheader()
        writer.writerows(failures)

    (REPORTS_DIR / f"{prefix}retrieval_trace.jsonl").write_text("\n".join(trace_lines), encoding="utf-8")

    print("\n" + "=" * 60)
    print("\n".join(md_lines[:13]))
    print("=" * 60)
    return 0 if passed_count == total else 2


def case_has_conditions(result: Dict[str, Any], cases: List[Dict[str, Any]]) -> bool:
    c = next((x for x in cases if x["case_id"] == result["case_id"]), None)
    return bool(c and c.get("expected_conditions"))


async def _run_llm_judge(
    cases: List[Dict[str, Any]],
    results: List[Dict[str, Any]],
    limit: int = 20,
) -> Dict[str, Any]:
    """Optional non-overriding LLM judge scoring clarity, completeness, faithfulness, usefulness (1-5)."""
    from app.llm.factory import get_llm_provider

    provider = get_llm_provider()
    case_map = {c["case_id"]: c for c in cases}
    totals = {"clarity": 0.0, "completeness": 0.0, "faithfulness": 0.0, "usefulness": 0.0}
    scored = 0
    target_results = results[:limit] if limit and limit > 0 else results

    for idx, r in enumerate(target_results, 1):
        c = case_map.get(r["case_id"], {})
        prompt = (
            "Score this policy QA response from 1 to 5 on clarity, completeness, faithfulness, and usefulness. "
            "Return ONLY a JSON object with integer keys clarity, completeness, faithfulness, usefulness.\n"
            f"Question: {c.get('question', '')}\n"
            f"Expected Status: {c.get('expected_status', '')}\n"
            f"Actual Status: {r.get('actual_status', '')}\n"
            f"Answer: {(r.get('answer') or '')[:600]}"
        )
        try:
            if idx % 5 == 1 or idx == len(target_results):
                print(f"[JUDGE {idx}/{len(target_results)}] {r['case_id']}", flush=True)
            raw = await asyncio.wait_for(
                provider.generate_completion(prompt, max_tokens=120, temperature=0.0),
                timeout=15.0,
            )
            m = re.search(r"\{.*\}", str(raw), re.DOTALL)
            if not m:
                continue
            obj = json.loads(m.group(0))
            scores = {k: max(1, min(5, int(obj[k]))) for k in totals if k in obj}
            if len(scores) == 4:
                r["llm_judge"] = scores
                for k, v in scores.items():
                    totals[k] += v
                scored += 1
        except Exception:
            continue

    if not scored:
        return {}
    return {
        "scored_cases": scored,
        "non_overriding": True,
        "avg_clarity": round(totals["clarity"] / scored, 2),
        "avg_completeness": round(totals["completeness"] / scored, 2),
        "avg_faithfulness": round(totals["faithfulness"] / scored, 2),
        "avg_usefulness": round(totals["usefulness"] / scored, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run document-grounded evaluation suite.")
    parser.add_argument("--api-url", type=str, default=None, help="Base API URL (e.g. http://localhost:8000/api/v1). Omit to call ChatService directly.")
    parser.add_argument("--golden-dir", type=str, default=None, help="Directory containing golden .jsonl files")
    parser.add_argument("--golden-glob", type=str, default="*.jsonl", help="Glob pattern in golden dir")
    parser.add_argument("--case-ids", type=str, default=None, help="Comma-separated case_ids to run")
    parser.add_argument("--corpus-dir", type=str, default=None, help="Path to corpus dir containing manifest.json & claims_pinned.json")
    parser.add_argument("--claim-map", type=str, default=None, help="Optional v1-to-v2 claim UUID map JSON (resolves IDs in memory without editing golden files)")
    parser.add_argument("--org-id", type=str, default=None, help="Organization UUID to query")
    parser.add_argument("--workspace-id", type=str, default=None, help="Workspace ID to query")
    parser.add_argument("--report-prefix", type=str, default="", help="Prefix for output report files")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of test cases")
    parser.add_argument("--max-latency-ms", type=float, default=15000.0, help="Latency threshold in ms")
    parser.add_argument("--with-llm-judge", action="store_true", help="Run optional non-overriding LLM judge")
    parser.add_argument("--judge-limit", type=int, default=20, help="Max cases for LLM judge (0 = all)")
    args = parser.parse_args()
    exit_code = asyncio.run(run_evaluation(args))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
