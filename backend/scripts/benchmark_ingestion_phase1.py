"""Phase 1 ingestion benchmark: measures baseline vs concurrent, coalesced, and conflict-bucketed modes."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import tracemalloc
import uuid
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

CORPUS_ROOT = REPO_ROOT / "research" / "validation_50" / "raw_documents" / "Microsoft"
REPORTS_DIR = REPO_ROOT / "evaluation" / "reports"

BENCH_DOCS = [
    "Technical documentation/Microsoft Entra security operations guide - Microsoft Entra _ Microsoft Learn.pdf",
    "Refund and return policies/Microsoft subscription refund policy _ Microsoft Support.pdf",
    "Invoices or forms/Microsoft volume licensing invoices _ Microsoft Learn.pdf",
    "Contracts/Enterprise Agreement.pdf",
    "Hr Policies/SupplierComm Refresh July 2024 WebVersion.pdf",
]


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


async def run_benchmark(mode: str, concurrency: int) -> Dict[str, Any]:
    from app.extraction.unified_pipeline import UnifiedExtractionPipeline, UnifiedPipelineOptions
    from app.extraction.pipeline import global_extraction_pipeline
    from app.llm.factory import get_llm_provider
    from app.ingestion.universal_file_parser import UniversalFileParser

    # Configure mode flags on pipeline/settings
    if mode == "baseline":
        global_extraction_pipeline.enable_concurrency = False
        global_extraction_pipeline.enable_coalescing = False
        UnifiedExtractionPipeline.enable_conflict_bucketing = False
    elif mode == "concurrent":
        global_extraction_pipeline.enable_concurrency = True
        global_extraction_pipeline.concurrency_override = concurrency
        global_extraction_pipeline.enable_coalescing = False
        UnifiedExtractionPipeline.enable_conflict_bucketing = False
    elif mode == "coalescing":
        global_extraction_pipeline.enable_concurrency = False
        global_extraction_pipeline.enable_coalescing = True
        UnifiedExtractionPipeline.enable_conflict_bucketing = False
    elif mode == "combined":
        global_extraction_pipeline.enable_concurrency = True
        global_extraction_pipeline.concurrency_override = concurrency
        global_extraction_pipeline.enable_coalescing = True
        UnifiedExtractionPipeline.enable_conflict_bucketing = True

    # Wrap LLM extract_claims to count calls & latency without altering behavior
    llm = get_llm_provider()
    llm_latencies_ms: List[float] = []
    orig_extract = getattr(llm, "extract_claims", None)
    if orig_extract is not None:
        async def _counted_extract(*args, **kwargs):
            t0 = time.perf_counter()
            try:
                return await orig_extract(*args, **kwargs)
            finally:
                llm_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        llm.extract_claims = _counted_extract

    tracemalloc.start()
    doc_results: List[Dict[str, Any]] = []
    t_all0 = time.perf_counter()

    for rel_path in BENCH_DOCS:
        fpath = CORPUS_ROOT / rel_path
        raw_bytes = fpath.read_bytes()
        parsed_text = UniversalFileParser.parse_file(filename=fpath.name, raw_bytes=raw_bytes, doc_title=fpath.stem)
        norm_source = _norm_ws(parsed_text)

        calls_before = len(llm_latencies_ms)
        t0 = time.perf_counter()
        opts = UnifiedPipelineOptions(
            organization_id=uuid.UUID("e7a10000-0000-4000-8000-000000000010"),
            source_id=uuid.uuid5(uuid.NAMESPACE_URL, f"bench:{rel_path}"),
            document_type="policy",
            doc_title=fpath.stem,
            external_id=rel_path,
            persist_to_db=False,
            parsed_content=parsed_text if mode != "baseline" else None,
        )
        res = await UnifiedExtractionPipeline.execute(
            filename=fpath.name,
            raw_bytes=raw_bytes,
            options=opts,
        )
        elapsed_s = round(time.perf_counter() - t0, 3)
        calls_used = len(llm_latencies_ms) - calls_before
        span_valid = sum(
            1 for c in res.candidates
            if c.evidence_text_span and _norm_ws(c.evidence_text_span) in norm_source
        )
        m = res.metrics or {}
        doc_results.append({
            "relative_path": rel_path,
            "duration_s": elapsed_s,
            "llm_calls": calls_used,
            "total_units": m.get("total_units", 0),
            "candidates": len(res.candidates),
            "approved": m.get("approved", 0),
            "review": m.get("review", 0),
            "rejected": m.get("rejected", 0),
            "span_valid": span_valid,
            "conflict_checks_executed": m.get("conflict_checks_executed"),
            "conflicts_found": len(res.conflicts),
        })
        print(
            f"[{mode}] {fpath.name[:42]:42} | {elapsed_s:6.2f}s | llm_calls={calls_used:2d} | "
            f"claims={len(res.candidates):2d} | span_valid={span_valid}/{len(res.candidates)}",
            flush=True,
        )

    total_time_s = round(time.perf_counter() - t_all0, 3)
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    total_claims = sum(d["candidates"] for d in doc_results)
    total_span_valid = sum(d["span_valid"] for d in doc_results)
    summary = {
        "mode": mode,
        "concurrency": concurrency,
        "total_time_s": total_time_s,
        "llm_call_count": len(llm_latencies_ms),
        "avg_llm_latency_ms": round(sum(llm_latencies_ms) / max(1, len(llm_latencies_ms)), 2),
        "total_claims": total_claims,
        "total_approved": sum(d["approved"] for d in doc_results),
        "total_review": sum(d["review"] for d in doc_results),
        "total_rejected": sum(d["rejected"] for d in doc_results),
        "evidence_span_validity_pct": round((total_span_valid / max(1, total_claims)) * 100, 1),
        "peak_traced_mb": round(peak_bytes / (1024 * 1024), 2),
        "documents": doc_results,
    }
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = REPORTS_DIR / f"ingestion_phase1_{mode}.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nSaved {out_path}: total={total_time_s}s, llm_calls={len(llm_latencies_ms)}, span_valid={summary['evidence_span_validity_pct']}%")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Phase 1 ingestion performance.")
    parser.add_argument("--mode", choices=["baseline", "concurrent", "coalescing", "combined"], default="baseline")
    parser.add_argument("--concurrency", type=int, default=3)
    args = parser.parse_args()
    asyncio.run(run_benchmark(args.mode, args.concurrency))


if __name__ == "__main__":
    main()
