"""
Layer 5: Candidate Extraction & Source-Aware Verification Pipeline.
Orchestrates Layer 4 Evidence -> Candidate Discovery -> Section Coalescing -> Bounded Concurrent Extraction -> Plugin Verification -> Completeness Ledger.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, List, Optional, Tuple

from app.core.config import settings
from app.extraction.candidate_discovery import CandidateDiscoveryEngine
from app.extraction.completeness_ledger import CompletenessLedger
from app.extraction.models import CandidateClaim, ExtractionStrategyType, Layer5ExtractionResult, UnitOutcome
from app.extraction.plugins import VerificationPluginManager
from app.extraction.strategy_router import StrategyRouter
from app.ingestion.envelope import CanonicalSourceEnvelope
from app.ingestion.parsers.evidence_model import ParsedEvidenceResult, ParsedEvidenceUnit

logger = logging.getLogger(__name__)


def _resolve_extraction_concurrency(override: Optional[int] = None) -> int:
    if override is not None and override >= 1:
        return override
    cfg_val = getattr(settings, "extraction_concurrency", None)
    if cfg_val is not None and int(cfg_val) >= 1:
        return int(cfg_val)
    prov = (getattr(settings, "llm_provider", "ollama") or "ollama").lower().strip()
    if prov in ("openai", "openrouter", "ox-alpha", "ox_alpha", "oxalpha"):
        return max(1, int(getattr(settings, "openrouter_extraction_concurrency", 3)))
    return 3


class _InFlightTokenBudget:
    """Async token-budget semaphore to prevent exceeding OpenRouter in-flight token limits."""

    def __init__(self, max_tokens: int):
        self.max_tokens = max(4096, int(max_tokens))
        self.in_flight = 0
        self._cond = asyncio.Condition()

    async def acquire(self, est_tokens: int) -> int:
        tokens = min(self.max_tokens, max(512, est_tokens))
        async with self._cond:
            while self.in_flight + tokens > self.max_tokens and self.in_flight > 0:
                await self._cond.wait()
            self.in_flight += tokens
            return tokens

    async def release(self, tokens: int) -> None:
        async with self._cond:
            self.in_flight = max(0, self.in_flight - tokens)
            self._cond.notify_all()


def _is_transient_error(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError)):
        return True
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(tok in msg for tok in ("timeout", "timed out", "temporarily unavailable", "rate limit", "429", "402", "in_flight_budget_exhausted", "502", "503"))


def _coalesce_units_by_section(
    eligible_items: List[Tuple[int, ParsedEvidenceUnit, ExtractionStrategyType]],
    max_chars: int = 2000,
) -> List[Tuple[int, ParsedEvidenceUnit, ExtractionStrategyType]]:
    """
    Coalesce adjacent short LLM_SEMANTIC prose units sharing the same section heading into ~1,500-2,500 char chunks
    while keeping tables, lists, headings, and non-LLM strategies separate and preserving constituent provenance.
    """
    if not eligible_items:
        return []

    coalesced: List[Tuple[int, ParsedEvidenceUnit, ExtractionStrategyType]] = []
    buf_group: List[Tuple[int, ParsedEvidenceUnit, ExtractionStrategyType]] = []
    buf_len = 0

    def _flush() -> None:
        nonlocal buf_group, buf_len
        if not buf_group:
            return
        if len(buf_group) == 1:
            coalesced.append(buf_group[0])
        else:
            first_idx, first_unit, first_strat = buf_group[0]
            merged_text = "\n".join(u.content_text.strip() for _, u, _ in buf_group if u.content_text)
            provenance = [
                {
                    "unit_id": u.unit_id,
                    "page_number": (u.locator or {}).get("page") or (u.locator or {}).get("page_number"),
                    "section_path": list(u.section_path or u.hierarchical_context or []),
                    "char_start": u.char_start,
                    "char_end": u.char_end,
                }
                for _, u, _ in buf_group
            ]
            merged_meta = dict(first_unit.metadata or {})
            merged_meta["coalesced_units"] = provenance
            merged_unit = first_unit.model_copy(
                update={
                    "content_text": merged_text,
                    "char_end": buf_group[-1][1].char_end,
                    "metadata": merged_meta,
                }
            )
            coalesced.append((first_idx, merged_unit, first_strat))
        buf_group = []
        buf_len = 0

    for orig_idx, unit, strategy in eligible_items:
        is_mergeable = (
            strategy == ExtractionStrategyType.LLM_SEMANTIC
            and unit.block_type not in ("table_row", "list_item", "heading", "json_object", "sql_ddl")
            and len(unit.content_text or "") < max_chars
        )
        if not is_mergeable:
            _flush()
            coalesced.append((orig_idx, unit, strategy))
            continue

        if not buf_group:
            buf_group.append((orig_idx, unit, strategy))
            buf_len = len(unit.content_text or "")
            continue

        prev_unit = buf_group[-1][1]
        cur_sec = tuple(unit.section_path or unit.hierarchical_context or [])
        prev_sec = tuple(prev_unit.section_path or prev_unit.hierarchical_context or [])
        cur_page = (unit.locator or {}).get("page") or (unit.locator or {}).get("page_number")
        prev_page = (prev_unit.locator or {}).get("page") or (prev_unit.locator or {}).get("page_number")
        same_page = (cur_page is None or prev_page is None or cur_page == prev_page)
        no_hard_boundary = not re.match(r"^(?:section\s+\d+|\d+(?:\.\d+)*\s+[A-Z])", (unit.content_text or "").strip())
        same_section = cur_sec == prev_sec
        next_len = buf_len + 1 + len(unit.content_text or "")
        if same_section and same_page and no_hard_boundary and next_len <= max_chars:
            buf_group.append((orig_idx, unit, strategy))
            buf_len = next_len
        else:
            _flush()
            buf_group.append((orig_idx, unit, strategy))
            buf_len = len(unit.content_text or "")

    _flush()
    return coalesced


class Layer5ExtractionPipeline:
    """End-to-end orchestrator for Layer 5."""

    def __init__(
        self,
        strategy_router: StrategyRouter | None = None,
        plugin_manager: VerificationPluginManager | None = None,
        enable_concurrency: bool = True,
        enable_coalescing: bool = True,
        concurrency_override: Optional[int] = None,
    ):
        self.router = strategy_router or StrategyRouter()
        self.plugin_manager = plugin_manager or VerificationPluginManager()
        self.enable_concurrency = enable_concurrency
        self.enable_coalescing = enable_coalescing
        self.concurrency_override = concurrency_override

    async def _extract_with_retry(
        self,
        unit: ParsedEvidenceUnit,
        strategy: ExtractionStrategyType,
        unit_timeout: float,
    ) -> List[CandidateClaim]:
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return await asyncio.wait_for(self.router.extract(unit, strategy), timeout=unit_timeout)
            except Exception as exc:
                last_exc = exc
                if attempt == 0 and _is_transient_error(exc):
                    await asyncio.sleep(0.5)
                    continue
                raise
        raise last_exc  # pragma: no cover

    async def process_envelope(
        self,
        envelope: CanonicalSourceEnvelope,
        evidence_result: ParsedEvidenceResult,
        resume_checkpoint: Optional[dict] = None,
        on_chunk_progress=None,
    ) -> Layer5ExtractionResult:
        """Processes an evidence result through Layer 5 extraction and verification."""
        t0 = time.perf_counter()
        ledger = CompletenessLedger(envelope.envelope_id, envelope.asset_id)
        all_candidates: List[CandidateClaim] = []

        total_units = len(evidence_result.units)
        candidates_found = 0
        claims_extracted_count = 0
        claims_verified_count = 0
        claims_rejected_count = 0

        llm_extractor = getattr(self.router, "llm_extractor", None)
        if llm_extractor is not None:
            llm_extractor.reset_telemetry()
        eligible_items: List[Tuple[int, ParsedEvidenceUnit, ExtractionStrategyType]] = []
        orig_unit_text: dict[str, str] = {}
        descriptive_retained = 0
        descriptive_discarded = 0
        for idx, unit in enumerate(evidence_result.units):
            orig_unit_text[unit.unit_id] = unit.content_text or ""
            is_eligible, strategy, reason = CandidateDiscoveryEngine.is_candidate(unit)
            if reason == "Policy-relevant descriptive privacy/data-use prose routed to LLM semantic extraction.":
                descriptive_retained += 1
            elif not is_eligible and reason in (
                "Informational prose without normative constraints.",
                "Prose unit classified as non-rule context (hedging, capability, promotional).",
            ):
                descriptive_discarded += 1
            if not is_eligible:
                ledger.record_entry(
                    unit_id=unit.unit_id,
                    block_type=unit.block_type,
                    candidate_status="skipped",
                    outcome=UnitOutcome.SKIPPED_WITH_REASON,
                    extractor_used="none",
                    failure_reason=reason,
                )
                continue
            candidates_found += 1
            eligible_items.append((idx, unit, strategy))

        work_items = (
            _coalesce_units_by_section(eligible_items)
            if self.enable_coalescing
            else eligible_items
        )

        unit_timeout = float(getattr(settings, "extraction_unit_timeout_seconds", 45.0))
        prov_now = (getattr(settings, "llm_provider", "ollama") or "ollama").lower().strip()
        is_gemini_openai = prov_now == "openai" and "generativelanguage.googleapis.com" in (getattr(settings, "openai_base_url", "") or "").lower()
        if prov_now == "ollama":
            unit_timeout = max(unit_timeout, 120.0)
        elif is_gemini_openai:
            unit_timeout = max(unit_timeout, 95.0)
        concurrency = _resolve_extraction_concurrency(self.concurrency_override) if self.enable_concurrency else 1
        semaphore = asyncio.Semaphore(concurrency)
        token_budget = _InFlightTokenBudget(
            int(getattr(settings, "openrouter_max_in_flight_tokens", 50000))
        )
        max_out_tokens = int(getattr(settings, "llm_extraction_max_tokens", 2048))

        cp = resume_checkpoint or {}
        restored_chunk_claims: dict[str, list[dict]] = dict(cp.get("completed_chunk_claims") or {})
        failed_chunks: list[dict] = list(cp.get("failed_chunks") or [])
        completed_units_count = int(cp.get("units_completed") or 0)
        chunks_total = len(work_items)
        chunks_completed = len(restored_chunk_claims)
        progress_lock = asyncio.Lock()

        async def _run_one(chunk_idx: int, item: Tuple[int, ParsedEvidenceUnit, ExtractionStrategyType]):
            orig_idx, unit, strategy = item
            key = str(chunk_idx)
            if key in restored_chunk_claims:
                claims = [CandidateClaim.model_validate(cd) for cd in restored_chunk_claims[key]]
                return orig_idx, unit, strategy, claims

            async with semaphore:
                est_tokens = (len(unit.content_text or "") // 3) + max_out_tokens + 600
                held = await token_budget.acquire(est_tokens) if strategy == ExtractionStrategyType.LLM_SEMANTIC else 0
                try:
                    extracted = await self._extract_with_retry(unit, strategy, unit_timeout)
                    if is_gemini_openai and strategy == ExtractionStrategyType.LLM_SEMANTIC:
                        await asyncio.sleep(4.2)
                finally:
                    if held:
                        await token_budget.release(held)

            if on_chunk_progress is not None:
                async with progress_lock:
                    nonlocal chunks_completed, completed_units_count
                    chunks_completed += 1
                    constituent = (unit.metadata or {}).get("coalesced_units")
                    completed_units_count += len(constituent) if isinstance(constituent, list) else 1
                    restored_chunk_claims[key] = [c.model_dump(mode="json") for c in extracted]
                    await on_chunk_progress({
                        "chunks_total": chunks_total,
                        "chunks_completed": chunks_completed,
                        "last_completed_chunk": chunk_idx + 1,
                        "units_total": total_units,
                        "units_completed": min(completed_units_count, total_units),
                        "claims_extracted": sum(len(v) for v in restored_chunk_claims.values()),
                        "failed_chunks": failed_chunks,
                        "completed_chunk_claims": restored_chunk_claims,
                    })
            return orig_idx, unit, strategy, extracted

        llm_indices = [
            c_idx for c_idx, (_, _, strat) in enumerate(work_items)
            if strat == ExtractionStrategyType.LLM_SEMANTIC and str(c_idx) not in restored_chunk_claims
        ]
        can_batch_llm = (
            len(llm_indices) >= 3
            and hasattr(getattr(llm_extractor, "provider", None), "extract_claims_batch")
            and type(self.router.extract).__name__ != "MagicMock"
        )

        raw_results_map: Dict[int, Any] = {}
        if can_batch_llm:
            from app.extraction.extractors.llm_extractor import DailyQuotaExhaustedError

            # Group adjacent LLM_SEMANTIC chunks into 2-3 chunk batches (<= 4500 chars)
            llm_batches: List[List[int]] = []
            cur_batch: List[int] = []
            cur_chars = 0
            for c_idx in llm_indices:
                u_len = len(work_items[c_idx][1].content_text or "")
                if cur_batch and (len(cur_batch) >= 3 or (cur_chars + u_len > 4500 and len(cur_batch) >= 2)):
                    llm_batches.append(cur_batch)
                    cur_batch = []
                    cur_chars = 0
                cur_batch.append(c_idx)
                cur_chars += u_len
            if cur_batch:
                llm_batches.append(cur_batch)

            for b_idxs in llm_batches:
                batch_units = [work_items[i][1] for i in b_idxs]
                async with semaphore:
                    est_tokens = sum(len(u.content_text or "") // 3 for u in batch_units) + max_out_tokens + 600
                    held = await token_budget.acquire(est_tokens)
                    try:
                        batch_map = await asyncio.wait_for(
                            llm_extractor.extract_from_batch(batch_units),
                            timeout=max(unit_timeout, 120.0),
                        )
                        if is_gemini_openai:
                            await asyncio.sleep(4.2)
                    except DailyQuotaExhaustedError:
                        raise
                    except Exception as b_exc:
                        batch_map = {i_u.unit_id: b_exc for i_u in batch_units}
                    finally:
                        if held:
                            await token_budget.release(held)

                for c_idx in b_idxs:
                    orig_idx, unit, strategy = work_items[c_idx]
                    val = batch_map.get(unit.unit_id, [])
                    if isinstance(val, BaseException):
                        raw_results_map[c_idx] = val
                    else:
                        raw_results_map[c_idx] = (orig_idx, unit, strategy, val)

        remaining_indices = [c_idx for c_idx in range(len(work_items)) if c_idx not in raw_results_map]
        if self.enable_concurrency and len(remaining_indices) > 1:
            rem_results = await asyncio.gather(
                *(_run_one(c_idx, work_items[c_idx]) for c_idx in remaining_indices),
                return_exceptions=True,
            )
            for c_idx, r in zip(remaining_indices, rem_results):
                raw_results_map[c_idx] = r
        else:
            for c_idx in remaining_indices:
                try:
                    raw_results_map[c_idx] = await _run_one(c_idx, work_items[c_idx])
                except Exception as exc:
                    raw_results_map[c_idx] = exc

        raw_results = [raw_results_map[c_idx] for c_idx in range(len(work_items))]

        # Preserve original unit order when recording ledger entries and candidates
        for c_idx, (item, res_or_exc) in enumerate(zip(work_items, raw_results)):
            orig_idx, unit, strategy = item
            if isinstance(res_or_exc, BaseException):
                logger.error("Extraction failed for unit %s: %s", unit.unit_id, str(res_or_exc))
                failed_chunks.append({"chunk_idx": c_idx, "unit_id": unit.unit_id, "error": str(res_or_exc)})
                ledger.record_entry(
                    unit_id=unit.unit_id,
                    block_type=unit.block_type,
                    candidate_status="failed",
                    outcome=UnitOutcome.FAILED_RETRYABLE,
                    extractor_used=strategy.value,
                    failure_reason=str(res_or_exc),
                )
                continue

            _, unit, strategy, extracted_claims = res_or_exc
            claims_extracted_count += len(extracted_claims)
            unit_verified_all = True
            unit_failure_reason = None

            for claim in extracted_claims:
                is_valid, plugin_name, v_reason, details = self.plugin_manager.verify_candidate(
                    candidate=claim,
                    unit=unit,
                    raw_payload=envelope.raw_payload,
                )

                claim.verification_plugin = plugin_name
                claim.verification_details = details
                coalesced_subs = (unit.metadata or {}).get("coalesced_units")
                if isinstance(coalesced_subs, list) and len(coalesced_subs) > 1 and claim.evidence_text_span:
                    from app.services.evidence_locator_service import EvidenceLocatorService

                    best_sub_id = claim.unit_id
                    best_score = -1.0
                    for sub_meta in coalesced_subs:
                        sub_id = sub_meta.get("unit_id")
                        sub_txt = orig_unit_text.get(sub_id, "")
                        if not sub_txt:
                            continue
                        ok, _, sc, _, _ = EvidenceLocatorService.match_evidence_in_text(
                            claim.evidence_text_span,
                            sub_txt,
                            fuzzy_threshold=0.60,
                        )
                        if ok and sc > best_score:
                            best_score = sc
                            best_sub_id = sub_id
                    claim.unit_id = best_sub_id
                sv = dict(claim.structured_values or {})
                ev_match = (details or {}).get("evidence_match")
                if ev_match:
                    sv["evidence_match"] = ev_match
                    sv["evidence_match_score"] = (details or {}).get("match_score")
                if (details or {}).get("raw_evidence"):
                    sv["raw_evidence"] = details["raw_evidence"]
                claim.structured_values = sv

                if is_valid:
                    claim.status = "verified"
                    if ev_match == "semantic_verified" and float((details or {}).get("match_score", 1.0)) < 0.85:
                        claim.is_ambiguous = True
                        claim.ambiguity_reason = claim.ambiguity_reason or "SEMANTIC_EVIDENCE_MATCH"
                        claim.review_reason = claim.review_reason or "semantic_evidence_match"
                    claims_verified_count += 1
                else:
                    claim.status = "rejected"
                    claim.confidence = round(claim.confidence * 0.5, 2)
                    claims_rejected_count += 1
                    unit_verified_all = False
                    unit_failure_reason = v_reason

                all_candidates.append(claim)

            if not extracted_claims:
                outcome = UnitOutcome.PROCESSED_NO_CLAIMS
                status_str = "no_claims"
            elif any(getattr(c, "is_ambiguous", False) for c in extracted_claims):
                outcome = UnitOutcome.NEEDS_REVIEW
                status_str = "needs_review"
                unit_failure_reason = "Ambiguous cell or layout structure flagged for review"
            elif unit_verified_all:
                outcome = UnitOutcome.PROCESSED_WITH_CLAIMS
                status_str = "verified"
            else:
                outcome = UnitOutcome.PROCESSED_WITH_CLAIMS
                status_str = "extracted"

            ledger.record_entry(
                unit_id=unit.unit_id,
                block_type=unit.block_type,
                candidate_status=status_str,
                outcome=outcome,
                extractor_used=strategy.value,
                verification_plugin=extracted_claims[0].verification_plugin if extracted_claims else None,
                verification_passed=unit_verified_all and bool(extracted_claims),
                claims_count=len(extracted_claims),
                failure_reason=unit_failure_reason,
            )

        summary = ledger.get_summary()
        summary["extraction_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        summary["coalesced_chunks"] = len(work_items)
        llm_tel = llm_extractor.get_telemetry() if llm_extractor is not None else {}
        llm_calls = max(1, llm_tel.get("llm_calls", 0))
        fb_rate = round(llm_tel.get("fallback_events", 0) / llm_calls, 3) if llm_tel.get("llm_calls", 0) else 0.0
        if fb_rate > 0.5 and llm_tel.get("llm_calls", 0) >= 4:
            logger.warning(
                "High LLM fallback rate (%.1f%%, 402=%d, trunc=%d) for asset=%s",
                fb_rate * 100,
                llm_tel.get("provider_402_errors", 0),
                llm_tel.get("truncations", 0),
                envelope.asset_id,
            )
        summary["concurrency_used"] = concurrency
        summary["llm_telemetry"] = llm_tel
        summary["llm_fallback_rate"] = fb_rate
        summary["descriptive_units_retained"] = descriptive_retained
        summary["descriptive_units_discarded"] = descriptive_discarded

        return Layer5ExtractionResult(
            envelope_id=envelope.envelope_id,
            asset_id=envelope.asset_id,
            total_evidence_units_received=total_units,
            candidates_discovered=candidates_found,
            claims_extracted=claims_extracted_count,
            claims_verified=claims_verified_count,
            claims_rejected=claims_rejected_count,
            completeness_score=summary["completeness_score"],
            candidates=all_candidates,
            ledger_summary=summary,
        )


# Global singleton instance
global_extraction_pipeline = Layer5ExtractionPipeline()
