"""Strict endpoint-specific semantic equivalence comparator for all 13 Batch 1 endpoints.

PB1-F04 corrective design:
- ZERO global field stripping: `timestamp` and `ts` are NEVER ignored anywhere.
  Audit, claim validity, document version, security event, and business timestamps
  are all compared strictly byte-for-value.
- Exact expected 13-endpoint family set is REQUIRED in both baseline and optimized
  snapshots; omitting or adding an endpoint family fails equivalence.
- Includes comprehensive negative controls (`--self-test`) demonstrating rejection
  of timestamp, nested `timestamp`/`ts`, validity/security timestamp, tenant scope,
  record ID, pagination, ordering, status, and omitted-family mutations.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from typing import Any

EXPECTED_ENDPOINTS: tuple[str, ...] = (
    "audit_logs_100",
    "audit_summary",
    "auth_me",
    "claims_50",
    "claims_lifecycle_summary",
    "conflicts_pending",
    "document_artifacts",
    "documents_50",
    "folders_flat",
    "folders_tree",
    "health",
    "sources_50",
    "sources_catalog",
)

# No field names are globally stripped. All business, audit, validity, and security
# timestamps are preserved and compared verbatim.
ENDPOINT_FIELD_NORMALIZATIONS: dict[str, tuple[str, ...]] = {}


def _canonicalize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _canonicalize(v) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return [_canonicalize(v) for v in obj]
    return obj


def canonical_digest(status: int, body: Any) -> str:
    payload = json.dumps({"status": status, "body": _canonicalize(body)}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest().upper()


def _check_list_ids(name: str, a: list[Any], b: list[Any], *, ordered: bool, id_key: str = "id") -> list[str]:
    errs: list[str] = []
    if len(a) != len(b):
        errs.append(f"{name}: length mismatch {len(a)} != {len(b)}")
        return errs
    ids_a = [row.get(id_key) for row in a if isinstance(row, dict)]
    ids_b = [row.get(id_key) for row in b if isinstance(row, dict)]
    if ordered:
        if ids_a != ids_b:
            errs.append(f"{name}: ordered {id_key} sequence mismatch")
    else:
        if sorted(str(x) for x in ids_a) != sorted(str(x) for x in ids_b):
            errs.append(f"{name}: unordered {id_key} set mismatch")
    return errs


def compare_endpoint(endpoint: str, base_rec: dict[str, Any], opt_rec: dict[str, Any]) -> list[str]:
    """Compare baseline vs optimized snapshot record for one endpoint family strictly."""
    errs: list[str] = []
    if base_rec["status"] != opt_rec["status"]:
        return [f"{endpoint}: HTTP status mismatch {base_rec['status']} != {opt_rec['status']}"]
    a = _canonicalize(base_rec["body"])
    b = _canonicalize(opt_rec["body"])

    if endpoint in ("documents_50", "claims_50", "sources_50", "folders_flat", "folders_tree"):
        if not isinstance(a, list) or not isinstance(b, list):
            return [f"{endpoint}: expected list response"]
        errs.extend(_check_list_ids(endpoint, a, b, ordered=True))
    elif endpoint == "conflicts_pending":
        if not isinstance(a, list) or not isinstance(b, list):
            return [f"{endpoint}: expected list response"]
        errs.extend(_check_list_ids(endpoint, a, b, ordered=False))
    elif endpoint == "audit_logs_100":
        for key in ("total", "limit", "offset"):
            if a.get(key) != b.get(key):
                errs.append(f"{endpoint}: pagination '{key}' mismatch {a.get(key)} != {b.get(key)}")
        errs.extend(_check_list_ids(f"{endpoint}.logs", a.get("logs", []), b.get("logs", []), ordered=True, id_key="audit_id"))
    elif endpoint == "document_artifacts":
        for key in ("claims", "conflicts"):
            if isinstance(a.get(key), list) and isinstance(b.get(key), list):
                errs.extend(_check_list_ids(f"{endpoint}.{key}", a[key], b[key], ordered=False))
    elif endpoint == "sources_catalog":
        errs.extend(_check_list_ids(f"{endpoint}.connectors", a.get("connectors", []), b.get("connectors", []), ordered=True))

    # Full canonical JSON equality — preserves ALL timestamps, scope, IDs, and nested fields.
    if a != b:
        errs.append(
            f"{endpoint}: canonical JSON body mismatch "
            f"(base_sha={canonical_digest(base_rec['status'], base_rec['body'])[:12]} "
            f"opt_sha={canonical_digest(opt_rec['status'], opt_rec['body'])[:12]})"
        )
    return errs


def compare_all(
    base_snapshots: dict[str, dict[str, Any]],
    opt_snapshots: dict[str, dict[str, Any]],
    *,
    expected_endpoints: tuple[str, ...] = EXPECTED_ENDPOINTS,
) -> dict[str, Any]:
    expected_set = set(expected_endpoints)
    mismatches: dict[str, list[str]] = {}
    digests: dict[str, dict[str, str]] = {}

    missing_base = sorted(expected_set - set(base_snapshots))
    missing_opt = sorted(expected_set - set(opt_snapshots))
    extra_base = sorted(set(base_snapshots) - expected_set)
    extra_opt = sorted(set(opt_snapshots) - expected_set)
    if missing_base:
        mismatches["__missing_baseline_endpoints__"] = missing_base
    if missing_opt:
        mismatches["__missing_optimized_endpoints__"] = missing_opt
    if extra_base:
        mismatches["__unexpected_baseline_endpoints__"] = extra_base
    if extra_opt:
        mismatches["__unexpected_optimized_endpoints__"] = extra_opt

    for k in sorted(expected_set & set(base_snapshots) & set(opt_snapshots)):
        digests[k] = {
            "baseline_sha256": canonical_digest(base_snapshots[k]["status"], base_snapshots[k]["body"]),
            "optimized_sha256": canonical_digest(opt_snapshots[k]["status"], opt_snapshots[k]["body"]),
        }
        errs = compare_endpoint(k, base_snapshots[k], opt_snapshots[k])
        if errs:
            mismatches[k] = errs

    return {
        "equivalent": len(mismatches) == 0,
        "expected_endpoint_count": len(expected_set),
        "endpoint_count": len(digests),
        "mismatches": mismatches,
        "digests": digests,
    }


def _make_full_13_fixture() -> dict[str, dict[str, Any]]:
    return {
        "audit_logs_100": {
            "status": 200,
            "body": {
                "total": 2, "limit": 100, "offset": 0,
                "logs": [
                    {"audit_id": "a1", "created_at": "2026-12-26T00:00:00Z", "timestamp": "2026-12-26T00:00:00Z", "ts": 1000, "meta": {"security_event_at": "2026-12-26T00:00:00Z"}},
                    {"audit_id": "a2", "created_at": "2026-12-26T00:01:00Z", "timestamp": "2026-12-26T00:01:00Z", "ts": 1060},
                ],
            },
        },
        "audit_summary": {"status": 200, "body": {"total_decisions": 2}},
        "auth_me": {"status": 200, "body": {"id": "u1", "organization_id": "o1"}},
        "claims_50": {
            "status": 200,
            "body": [
                {"id": "c1", "organization_id": "o1", "claim_text": "Rule A", "valid_from": "2026-01-01T00:00:00Z", "evidence": [{"id": "e1"}]},
                {"id": "c2", "organization_id": "o1", "claim_text": "Rule B", "valid_from": "2026-01-02T00:00:00Z", "evidence": [{"id": "e2"}]},
            ],
        },
        "claims_lifecycle_summary": {"status": 200, "body": {"total_claims": 2}},
        "conflicts_pending": {"status": 200, "body": [{"id": "cf1"}]},
        "document_artifacts": {"status": 200, "body": {"claims": [{"id": "c1"}], "conflicts": [{"id": "cf1"}]}},
        "documents_50": {"status": 200, "body": [{"id": "d1", "updated_at": "2026-12-26T00:00:00Z"}]},
        "folders_flat": {"status": 200, "body": [{"id": "f1"}]},
        "folders_tree": {"status": 200, "body": [{"id": "f1", "children": []}]},
        "health": {"status": 200, "body": {"status": "healthy", "database": True}},
        "sources_50": {"status": 200, "body": [{"id": "s1"}]},
        "sources_catalog": {"status": 200, "body": {"connectors": [{"id": "github"}]}},
    }


def run_negative_control() -> dict[str, Any]:
    base = _make_full_13_fixture()
    cases: dict[str, bool] = {}

    def _mut(fn):
        m = copy.deepcopy(base)
        fn(m)
        return not compare_all(base, m)["equivalent"]

    cases["changed_audit_created_at"] = _mut(lambda m: m["audit_logs_100"]["body"]["logs"][0].update(created_at="2099-01-01T00:00:00Z"))
    cases["changed_nested_timestamp"] = _mut(lambda m: m["audit_logs_100"]["body"]["logs"][0].update(timestamp="2099-01-01T00:00:00Z"))
    cases["changed_nested_ts"] = _mut(lambda m: m["audit_logs_100"]["body"]["logs"][0].update(ts=999999))
    cases["changed_validity_timestamp"] = _mut(lambda m: m["claims_50"]["body"][0].update(valid_from="2099-01-01T00:00:00Z"))
    cases["changed_security_event_timestamp"] = _mut(lambda m: m["audit_logs_100"]["body"]["logs"][0]["meta"].update(security_event_at="2099-01-01T00:00:00Z"))
    cases["changed_tenant_scope"] = _mut(lambda m: m["claims_50"]["body"][0].update(organization_id="o2"))
    cases["changed_record_identity"] = _mut(lambda m: m["claims_50"]["body"][0].update(id="c999"))
    cases["changed_pagination"] = _mut(lambda m: m["audit_logs_100"]["body"].update(total=1))
    cases["changed_order"] = _mut(lambda m: m["claims_50"]["body"].reverse())
    cases["changed_status"] = _mut(lambda m: m["health"].update(status=503))

    # Omitted endpoint family from BOTH snapshots must STILL fail closed!
    b_omit = copy.deepcopy(base)
    o_omit = copy.deepcopy(base)
    del b_omit["health"]
    del o_omit["health"]
    cases["omitted_endpoint_family_both"] = not compare_all(b_omit, o_omit)["equivalent"]

    # Positive control: all 13 identical
    cases["positive_all_13_identical"] = compare_all(base, copy.deepcopy(base))["equivalent"]

    return {"passed": all(cases.values()), "cases": cases}


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        res = run_negative_control()
        print(json.dumps(res, indent=2))
        raise SystemExit(0 if res["passed"] else 1)
    if len(sys.argv) != 3:
        raise SystemExit("Usage: compare_responses.py <baseline_snapshots.json> <optimized_snapshots.json>")
    b_data = json.loads(open(sys.argv[1], encoding="utf-8").read())
    o_data = json.loads(open(sys.argv[2], encoding="utf-8").read())
    report = compare_all(b_data, o_data)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["equivalent"] else 1)
