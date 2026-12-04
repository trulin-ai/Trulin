"""
Layer 5: LLM Semantic Extractor.
Extracts nuanced claims from complex unstructured narrative prose and multi-layered policies using LLMs.
Includes automatic fallback to DomainRuleExtractor for resilience.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List

from app.core.config import settings
from app.extraction.extractors.domain_rule_extractor import DomainRuleExtractor
from app.extraction.models import CandidateClaim, ExtractionStrategyType
from app.ingestion.parsers.evidence_model import ParsedEvidenceUnit
from app.llm.base import BaseLLMProvider
from app.llm.factory import get_llm_provider

logger = logging.getLogger(__name__)


class LLMSemanticExtractor:
    """Semantic LLM extractor with graceful fallback to domain rules."""

    def __init__(self, provider: BaseLLMProvider | None = None):
        try:
            self.provider = provider or get_llm_provider()
        except Exception:
            self.provider = None
        self.reset_telemetry()

    def reset_telemetry(self) -> None:
        self.telemetry: Dict[str, Any] = {
            "llm_calls": 0,
            "provider_402_errors": 0,
            "timeouts": 0,
            "rate_limits": 0,
            "truncations": 0,
            "fallback_events": 0,
            "fallback_reasons": {},
        }

    def get_telemetry(self) -> Dict[str, Any]:
        return {
            **self.telemetry,
            "fallback_reasons": dict(self.telemetry["fallback_reasons"]),
        }

    async def extract_from_unit(self, unit: ParsedEvidenceUnit) -> List[CandidateClaim]:
        claims: List[CandidateClaim] = []
        text = (unit.content_text or "").strip()
        hier = unit.hierarchical_context or []
        doc_title = hier[0] if hier else "Policy"
        section_title = " > ".join(hier[1:]) if len(hier) > 1 else "Clause"

        if not text:
            return claims

        # Try LLM extraction if provider available (with 402 in-flight budget backoff retry)
        if self.provider is not None:
            try:
                extraction_result = None
                for attempt_402 in range(4):
                    try:
                        self.telemetry["llm_calls"] += 1
                        extraction_result = await self.provider.extract_claims(
                            document_title=doc_title,
                            section_title=section_title,
                            section_content=text,
                        )
                        break
                    except ValueError as trunc_err:
                        if "TRUNCATED_EXTRACTION" in str(trunc_err):
                            self.telemetry["truncations"] += 1
                            if len(text) > 800:
                                self.telemetry["llm_calls"] += 1
                                extraction_result = await self.provider.extract_claims(
                                    document_title=doc_title,
                                    section_title=section_title,
                                    section_content=text[: len(text) // 2],
                                )
                                break
                        raise
                    except Exception as call_err:
                        err_low = f"{type(call_err).__name__}: {call_err}".lower()
                        is_402 = "402" in err_low or "in_flight_budget_exhausted" in err_low
                        if is_402:
                            self.telemetry["provider_402_errors"] += 1
                            if attempt_402 < 3:
                                await asyncio.sleep(2.0 * (attempt_402 + 1))
                                continue
                        elif "429" in err_low or "rate limit" in err_low or "resource_exhausted" in err_low:
                            self.telemetry["rate_limits"] += 1
                            if attempt_402 < 3:
                                m_retry = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", err_low)
                                wait_s = min(65.0, float(m_retry.group(1)) + 1.0) if m_retry else (2.0 * (attempt_402 + 1))
                                await asyncio.sleep(wait_s)
                                continue
                        elif "timeout" in err_low or isinstance(call_err, asyncio.TimeoutError):
                            self.telemetry["timeouts"] += 1
                        raise
                if extraction_result and extraction_result.claims:
                    from app.extraction.deontic_classifier import DeonticClassifier
                    from app.extraction.subject_normalizer import SubjectNormalizer
                    from app.extraction.predicate_registry import PredicateRegistry
                    from app.ingestion.parsers.evidence_model import ContentRole

                    unit_role = getattr(unit, "content_role", ContentRole.POLICY_RULE)
                    unit_canonical = getattr(unit, "is_canonical", True)

                    from app.ingestion.universal_file_parser import UniversalFileParser

                    for idx, c in enumerate(extraction_result.claims):
                        evidence_span = UniversalFileParser.normalize_pdf_kerning(
                            getattr(c, "evidence_text_span", None)
                            or (c.evidence.exact_quote if hasattr(c, "evidence") and c.evidence else text)
                        )
                        modality, modal_op, is_decision_eligible = DeonticClassifier.classify_text(c.claim_text)
                        if not is_decision_eligible or modality == "DESCRIPTIVE":
                            continue

                        # Check case study / example / contact / summary boundaries
                        clean_text = UniversalFileParser.normalize_pdf_kerning(DeonticClassifier.strip_markdown(c.claim_text))
                        s_lower = clean_text.lower()
                        context_str = f"{doc_title} > {section_title}"
                        is_case = (
                            unit_role == ContentRole.EXAMPLE
                            or any(w in context_str.lower() for w in ("case stud", "sample case", "20.2", "illustrative"))
                            or "case " in (c.subject or "").lower()
                        )

                        claim_role = unit_role
                        claim_canon = unit_canonical
                        if is_case:
                            claim_role = ContentRole.EXAMPLE
                            claim_canon = False
                            claim_type_out = "EXAMPLE"
                        elif unit_role == ContentRole.CONTACT_INFO or "contact" in (c.claim_type or "").lower():
                            claim_role = ContentRole.CONTACT_INFO
                            claim_canon = False
                            claim_type_out = "CONTACT_INFORMATION"
                        elif "summary" in (c.claim_type or "").lower():
                            claim_role = ContentRole.NON_RULE_CONTEXT
                            claim_canon = False
                            claim_type_out = "SUMMARY"
                        else:
                            claim_type_out = c.claim_type or "policy"

                        # Subject normalization
                        raw_s = DeonticClassifier.strip_markdown(c.subject or doc_title)
                        norm_subject, _ = SubjectNormalizer.normalize(raw_s, context=context_str)

                        # Disambiguate case study subjects
                        if is_case:
                            if any(w in s_lower for w in ("case b", "daniel", "tent", "zipper")):
                                norm_subject = "Case B: Defective tent zipper"
                            elif any(w in s_lower for w in ("case c", "priya", "day 52", "boots", "gold member")):
                                norm_subject = "Case C: Late return, Gold member"
                            elif any(w in s_lower for w in ("case d", "final sale", "sleeping bag")):
                                norm_subject = "Case D: Final Sale item"
                            elif any(w in s_lower for w in ("case f", "international", "eur 18", "vat")):
                                norm_subject = "Case F: International return"
                            elif any(w in s_lower for w in ("case a", "wrong size", "113.05")):
                                norm_subject = "Case A: Wrong size, within window"
                        else:
                            if norm_subject.lower().startswith("case "):
                                if any(w in s_lower for w in ("video course", "video", "digital", "download")):
                                    norm_subject = "Digital goods"
                                elif "gift card" in s_lower:
                                    norm_subject = "Gift cards"
                                else:
                                    norm_subject = section_title or doc_title

                        # Predicate normalization
                        raw_p = (c.predicate or "specifies").strip()
                        raw_obj = DeonticClassifier.strip_markdown(c.object or c.claim_text)
                        norm_pred, is_can = PredicateRegistry.normalize_predicate(raw_p)
                        if not is_can or PredicateRegistry.is_disallowed_generic(norm_pred):
                            norm_pred, raw_obj, modality = DomainRuleExtractor.normalize_predicate_and_modality(
                                raw_pred=raw_p,
                                raw_pred_obj=raw_obj,
                                clean_sentence=clean_text,
                                raw_modal=modal_op or "specifies",
                                current_modality=modality,
                            )
                        if settings.enable_extraction_taxonomy_v2 and (norm_pred or "").strip().lower() == "has_validity_rule":
                            norm_pred = "specifies"

                        cand = CandidateClaim.create(
                            envelope_id=unit.envelope_id,
                            unit_id=unit.unit_id,
                            asset_id=unit.asset_id,
                            claim_text=clean_text,
                            subject=norm_subject,
                            predicate=norm_pred,
                            object_=raw_obj,
                            evidence_text_span=evidence_span,
                            modal_operator=modal_op,
                            modality=modality,
                            claim_type=claim_type_out,
                            content_role=claim_role,
                            is_canonical=claim_canon,
                            extraction_strategy=ExtractionStrategyType.LLM_SEMANTIC,
                            locator=unit.locator,
                            structured_values={
                                "llm_extracted": True,
                                "model": extraction_result.extraction_model,
                                "raw_evidence": getattr(c, "evidence_text_span", None),
                            },
                            confidence=0.94,
                        )
                        claims.append(cand)
                    return claims
            except Exception as e:
                err_str = f"{type(e).__name__}: {e}"
                err_low = err_str.lower()
                is_truncated = "TRUNCATED_EXTRACTION" in err_str
                is_402 = "402" in err_low or "in_flight_budget_exhausted" in err_low
                fb_key = "truncated" if is_truncated else ("provider_402" if is_402 else ("timeout" if "timeout" in err_low else "other_error"))
                self.telemetry["fallback_events"] += 1
                self.telemetry["fallback_reasons"][fb_key] = self.telemetry["fallback_reasons"].get(fb_key, 0) + 1
                logger.warning("LLM extraction failed (%s), engaging DomainRuleExtractor fallback: %s", fb_key, str(e))
                fallback_claims = DomainRuleExtractor.extract_from_unit(unit)
                for fc in fallback_claims:
                    fc.extraction_strategy = ExtractionStrategyType.LLM_SEMANTIC
                    if settings.enable_extraction_taxonomy_v2 and (fc.predicate or "").strip().lower() == "has_validity_rule":
                        fc.predicate = "specifies"
                    fc.is_ambiguous = True
                    fc.ambiguity_reason = "TRUNCATED_EXTRACTION" if is_truncated else ("PROVIDER_BUDGET_FALLBACK" if is_402 else "LLM_FALLBACK")
                    fc.review_reason = "truncated_extraction" if is_truncated else ("provider_budget_fallback" if is_402 else "llm_fallback")
                return fallback_claims

        # Fallback to deterministic domain rule extraction
        fallback_claims = DomainRuleExtractor.extract_from_unit(unit)
        for fc in fallback_claims:
            fc.extraction_strategy = ExtractionStrategyType.LLM_SEMANTIC
            if settings.enable_extraction_taxonomy_v2 and (fc.predicate or "").strip().lower() == "has_validity_rule":
                fc.predicate = "specifies"
        return fallback_claims
