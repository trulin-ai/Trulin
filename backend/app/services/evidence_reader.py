"""
Phase 5 Constrained Evidence Reader & Deterministic Validators.

Replaces topic-specific canned templates with generic decision reasoning
(PERMITTED | PROHIBITED | CONDITIONAL | NOT_ESTABLISHED | DISPUTED)
validated deterministically against candidate claim IDs, modalities,
numbers, and verbatim source evidence.
"""

import re
from typing import Any, Dict, List, Optional

from app.schemas.chat import DecisionOutcome, EvidenceReaderResult, QuestionType


class EvidenceReader:
    """Constrained evidence reader with deterministic post-validation."""

    _PROHIBITION_RE = re.compile(
        r"\b(?:must\s+not|shall\s+not|may\s+not|cannot|can\s+not|prohibited|forbidden|not\s+(?:allowed|permitted))\b",
        re.IGNORECASE,
    )
    _PERMISSION_RE = re.compile(
        r"\b(?:may|is\s+allowed|are\s+allowed|permitted|authorized\s+to)\b",
        re.IGNORECASE,
    )
    _CONDITIONAL_RE = re.compile(
        r"\b(?:unless|except|only\s+if|provided\s+that|subject\s+to|when|prior\s+to)\b",
        re.IGNORECASE,
    )
    _NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")

    @classmethod
    def validate_result(
        cls,
        result: EvidenceReaderResult,
        candidate_claims: List[Dict[str, Any]],
    ) -> EvidenceReaderResult:
        """
        Phase 5.4 Deterministic Validators:
        - Every selected_claim_id exists in candidate_claims
        - PROHIBITED cannot rest solely on MAY or SHOULD
        - Every numeric token in rationale appears in a cited claim
        """
        errors: List[str] = []
        claims_by_id = {str(c.get("claim_id")): c for c in candidate_claims if c.get("claim_id")}

        valid_selected: List[str] = []
        for cid in result.selected_claim_ids:
            if cid not in claims_by_id:
                errors.append(f"unknown_claim_id:{cid}")
            else:
                valid_selected.append(cid)

        if result.decision == DecisionOutcome.PROHIBITED and valid_selected:
            modalities = {str(claims_by_id[cid].get("modality") or "").upper() for cid in valid_selected}
            has_prohibitive_text = any(
                cls._PROHIBITION_RE.search(str(claims_by_id[cid].get("claim_text", "")))
                for cid in valid_selected
            )
            if modalities.issubset({"MAY", "SHOULD"}) and not has_prohibitive_text:
                errors.append("prohibited_decision_cannot_rest_on_may_or_should")

        if valid_selected and result.rationale:
            cited_numbers = set()
            for cid in valid_selected:
                cited_numbers.update(cls._NUMBER_RE.findall(str(claims_by_id[cid].get("claim_text", ""))))
            rationale_numbers = set(cls._NUMBER_RE.findall(result.rationale))
            ungrounded_nums = rationale_numbers - cited_numbers
            if ungrounded_nums:
                errors.append(f"ungrounded_numbers:{sorted(ungrounded_nums)}")

        if errors:
            return EvidenceReaderResult(
                decision=DecisionOutcome.NOT_ESTABLISHED,
                selected_claim_ids=[],
                evidence_roles={},
                conditions=[],
                exceptions=[],
                missing_evidence=["Deterministic validation rejected unsupported decision."],
                rationale="Unable to establish a validated policy decision from the cited claims.",
                validated=False,
                validation_errors=errors,
            )
        return result

    @classmethod
    def read_evidence(
        cls,
        question: str,
        intent: str,
        candidate_claims: List[Dict[str, Any]],
        has_conflicts: bool = False,
    ) -> EvidenceReaderResult:
        """Deterministically reasons over candidate claims into a validated EvidenceReaderResult."""
        if not candidate_claims:
            return EvidenceReaderResult(
                decision=DecisionOutcome.NOT_ESTABLISHED,
                missing_evidence=["No eligible governing claims retrieved."],
                rationale="No relevant authorized policy claims were found.",
            )

        if has_conflicts:
            cids = [str(c.get("claim_id")) for c in candidate_claims if c.get("claim_id")]
            return EvidenceReaderResult(
                decision=DecisionOutcome.DISPUTED,
                selected_claim_ids=cids,
                evidence_roles={cid: "conflicting_rule" for cid in cids},
                rationale="Conflicting policy rules were retrieved across governing sources.",
            )

        primary = candidate_claims[0]
        primary_id = str(primary.get("claim_id") or "cl_1")
        primary_text = str(primary.get("claim_text") or "")
        primary_mod = str(primary.get("modality") or "UNSPECIFIED").upper()

        has_prohibition = bool(cls._PROHIBITION_RE.search(primary_text)) or primary_mod == "CANNOT"
        has_condition = bool(cls._CONDITIONAL_RE.search(primary_text))
        has_permission = bool(cls._PERMISSION_RE.search(primary_text)) or primary_mod == "MAY"

        if intent == QuestionType.ACTION_ASSESSMENT.value:
            if has_prohibition and not has_condition:
                decision = DecisionOutcome.PROHIBITED
            elif has_condition or (has_prohibition and has_condition):
                decision = DecisionOutcome.CONDITIONAL
            elif has_permission:
                decision = DecisionOutcome.PERMITTED
            elif primary_mod == "MUST":
                decision = DecisionOutcome.CONDITIONAL
            else:
                decision = DecisionOutcome.NOT_ESTABLISHED
        else:
            if primary_mod == "UNSPECIFIED" and not (has_prohibition or has_permission):
                decision = DecisionOutcome.NOT_ESTABLISHED
            elif has_condition:
                decision = DecisionOutcome.CONDITIONAL
            elif has_prohibition:
                decision = DecisionOutcome.PROHIBITED
            else:
                decision = DecisionOutcome.PERMITTED

        raw = EvidenceReaderResult(
            decision=decision,
            selected_claim_ids=[primary_id] if decision != DecisionOutcome.NOT_ESTABLISHED else [],
            evidence_roles={primary_id: "primary_rule"} if decision != DecisionOutcome.NOT_ESTABLISHED else {},
            rationale=primary_text if decision != DecisionOutcome.NOT_ESTABLISHED else "Evidence does not establish a clear decision.",
        )
        return cls.validate_result(raw, candidate_claims)
