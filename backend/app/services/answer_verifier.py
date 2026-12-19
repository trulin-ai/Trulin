"""
Answer Verifier Service for Copilot Grounding.

Inspects LLM outputs to guarantee evidence-first integrity:
1. Validates all inline [Source X] references against retrieved citations.
2. Cross-checks numerical, currency, duration, and policy entities against source evidence.
3. Identifies omitted conflict caveats when underlying claims are disputed.
4. Computes grounding confidence scores and returns actionable verification telemetry.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass
class AnswerVerificationResult:
    is_verified: bool
    verification_status: str  # "VERIFIED", "PARTIALLY_GROUNDED", "CITATION_MISMATCH", "UNVERIFIED", "NO_VERIFIED_RULE", "CLARIFICATION_NEEDED"
    grounding_score: float
    cited_source_indices: list[int] = field(default_factory=list)
    invalid_source_indices: list[int] = field(default_factory=list)
    unverified_numbers: list[str] = field(default_factory=list)
    hallucination_warnings: list[str] = field(default_factory=list)
    disputed_conflict_flagged: bool = False
    is_abstention: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_verified": self.is_verified,
            "verification_status": self.verification_status,
            "grounding_score": round(self.grounding_score, 2),
            "cited_source_indices": self.cited_source_indices,
            "invalid_source_indices": self.invalid_source_indices,
            "unverified_numbers": self.unverified_numbers,
            "hallucination_warnings": self.hallucination_warnings,
            "disputed_conflict_flagged": self.disputed_conflict_flagged,
            "is_abstention": self.is_abstention,
        }


class AnswerVerifier:
    """Enterprise-grade groundedness validator for Copilot responses."""

    # Regex patterns for citations and numerical assertions
    SOURCE_PATTERN = re.compile(r"\[(?:Source\s*)?(\d+)\]", re.IGNORECASE)
    # Extracts amounts ($500, €100), percentages (99.9%), durations (30 days, 24 hours), port numbers
    NUMERIC_ENTITY_PATTERN = re.compile(
        r"(?:\$\s*\d+(?:,\d{3})*(?:\.\d+)?|\b\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|percent|days|hours|minutes|seconds|months|years|port|users|seats|retries|dollars|usd)\b)",
        re.IGNORECASE,
    )
    _NEGATION_RE = re.compile(
        r"\b(?:not|cannot|can't|never|neither|nor|prohibited|unauthorized|forbidden|disallowed|won't|don't|doesn't|shall not|will not|does not|do not|may not|no refund|no license|in no event|not permitted|not allowed)\b",
        re.IGNORECASE,
    )
    _OBLIGATION_RE = re.compile(r"\b(?:must|shall|mandatory|is required to|are required to|required to|must always)\b", re.IGNORECASE)
    _PERMISSION_RE = re.compile(r"\b(?:may|optional|permitted to|is permitted|are permitted|allowed to|at discretion)\b", re.IGNORECASE)
    _CONDITION_RE = re.compile(r"\b(?:unless|except|only if|provided that|subject to|conditioned on|contingent upon)\b", re.IGNORECASE)
    _STOPWORDS = frozenset({
        "the", "and", "for", "that", "this", "with", "from", "into", "over", "under", "about",
        "upon", "have", "has", "had", "were", "was", "are", "is", "be", "been", "being", "will",
        "shall", "may", "can", "must", "should", "would", "could", "also", "only", "such", "any",
        "all", "each", "both", "other", "than", "then", "when", "where", "which", "while", "what",
        "your", "our", "their", "its", "they", "them", "who", "whom", "based", "authorized",
        "evidence", "reviewed", "additionally", "policy", "source", "rule", "operative", "supporting",
        "claim", "claims", "verified", "according", "section", "context", "note", "background",
        "explanatory", "does", "establish", "independent", "obligation", "not", "without", "per",
    })

    @classmethod
    def _stem_tokens(cls, text: str) -> set[str]:
        raw = re.findall(r"[a-z]{4,}", (text or "").lower())
        stems: set[str] = set()
        for tok in raw:
            if tok in cls._STOPWORDS:
                continue
            stem = re.sub(r"(?:ations|ation|ments|ment|ness|able|ible|ingly|edly|ies|ing|ed|es|s)$", "", tok)
            if len(stem) >= 3 and stem not in cls._STOPWORDS:
                stems.add(stem)
        return stems

    @staticmethod
    def _citation_text(citation: dict[str, Any]) -> str:
        parts = [
            str(citation.get("claim_text", "")),
            str(citation.get("verbatim_evidence", "")),
            str(citation.get("evidence_span", "")),
        ]
        evidence = citation.get("evidence")
        if isinstance(evidence, dict):
            parts.append(str(evidence.get("verbatim_quote", "")))
            parts.append(str(evidence.get("clause_text", "")))
        elif isinstance(evidence, str):
            parts.append(evidence)
        return " ".join(parts).strip()

    @classmethod
    def _is_non_assertion_line(cls, line: str) -> bool:
        s = line.strip()
        if not s:
            return True
        if s.startswith("#") or s.startswith("---"):
            return True
        if re.match(r"^(?:🔒|\*\*Scope:\*\*|\*\*Status:\*\*|\*\*Recommended Action:\*\*|\*\*Recommended Next Action:\*\*|\*\*Conflict Classification:\*\*|\*\(Explanatory background|\*\()", s):
            return True
        if re.match(r"^>\s*\[!NOTE\]", s):
            return True
        if re.match(r"^>\s*\*\(Explanatory background only", s):
            return True
        if "Additional uncited section text is available in the source document" in s:
            return True
        if re.match(r"^\*\([^)]+Trust:\s*\d", s):
            return True
        if re.match(r"^Source attribution:\s+.+\(trust score \d+\.\d{2}\)\s+\[Source \d+\]\.$", s):
            return True
        return False

    @classmethod
    def _split_material_assertions(cls, text: str) -> list[str]:
        assertions: list[str] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if cls._is_non_assertion_line(line):
                continue
            # Preserve citation-bearing bullet/numbered lines intact; split prose on sentence boundaries
            if re.match(r"^[•\-*>]\s+", line):
                cleaned = re.sub(r"^[•\-*>]\s+(?:\[[ x]\]\s*)?", "", line).strip()
                if cleaned and not cls._is_non_assertion_line(cleaned):
                    assertions.append(cleaned)
                continue
            for sent in re.split(r"(?<=[.!?])\s+(?!\[Source\s*\d+\])(?=[A-Z\"'*\[])", line):
                sent_c = sent.strip()
                if sent_c and not cls._is_non_assertion_line(sent_c):
                    assertions.append(sent_c)
        return assertions

    @classmethod
    def _check_assertion_against_text(cls, assertion: str, source_text: str) -> list[str]:
        """Conservative claim-level checks against specific cited passage text."""
        issues: list[str] = []
        a_norm = re.sub(r"\s+", " ", assertion).strip()
        # Ignore markdown bold wrappers and source tags during semantic comparisons
        a_clean = cls.SOURCE_PATTERN.sub("", a_norm)
        a_clean = re.sub(r"\*\*|\*|`", "", a_clean).strip()
        if not re.search(r"[a-zA-Z0-9]", a_clean):
            return issues
        a_low = a_clean.lower()
        s_low = (source_text or "").lower()

        # Skip pure framing headers like "Condition:" / "Exception:" labels
        a_body = re.sub(
            r"^(?:supporting operative rule|verification requirement|term in [^:]+|condition|exception|path [ab][^:]*|bottom-line answer|based on the authorized evidence reviewed|additionally|however|furthermore|note):\s*",
            "",
            a_low,
        ).strip()
        # Skip short server-generated action-evaluation verdict label lines
        if re.match(r"^(?:decision governance verdict|policy findings & entitlements|verified operative claims|governance audit id)", a_low):
            return issues

        # 1. Negation / Polarity consistency
        # Short verbatim condition/exception qualifiers (e.g. "Applies provided that <clause>"
        # or "Exception applies where: <clause>") preserve the owning clause's trigger text.
        is_qualifier_line = bool(re.match(r"^(?:applies provided that|exception applies where:)", a_body))
        if is_qualifier_line:
            qual_clause = re.sub(r"^(?:applies provided that|exception applies where:)\s*", "", a_body).strip(" .")
            if qual_clause and qual_clause in s_low:
                return issues

        a_has_neg = bool(cls._NEGATION_RE.search(a_body))
        s_has_neg = bool(cls._NEGATION_RE.search(s_low))
        if a_has_neg and not s_has_neg:
            issues.append(f"Polarity mismatch: assertion introduces negation/prohibition absent from cited evidence ('{a_clean[:90]}').")
        elif s_has_neg and not a_has_neg:
            # Allow quoted/verbatim condition check to catch partial clauses; flag affirmative flip of prohibitive source
            issues.append(f"Polarity mismatch: assertion omits negation/prohibition present in cited evidence ('{a_clean[:90]}').")

        # 2. Deontic modality reversal (permission <-> obligation)
        a_has_obl = bool(cls._OBLIGATION_RE.search(a_body))
        a_has_perm = bool(cls._PERMISSION_RE.search(a_body)) and not re.search(r"\bmay not\b", a_body)
        s_has_obl = bool(cls._OBLIGATION_RE.search(s_low))
        s_has_perm = bool(cls._PERMISSION_RE.search(s_low)) and not re.search(r"\bmay not\b", s_low)
        if a_has_obl and s_has_perm and not s_has_obl:
            issues.append(f"Modality mismatch: assertion escalates permission ('may') to obligation ('must'/'required') ('{a_clean[:90]}').")
        elif a_has_perm and s_has_obl and not s_has_perm:
            issues.append(f"Modality mismatch: assertion weakens obligation ('must'/'required') to permission ('may'/'optional') ('{a_clean[:90]}').")

        # 3. Condition / Exception drop (only when assertion summarizes the rule, not a tiny label)
        if cls._CONDITION_RE.search(s_low) and not cls._CONDITION_RE.search(a_body) and len(a_body.split()) >= 5:
            # Do not flag when assertion is strictly shorter verbatim fragment matching source
            if a_body.rstrip(".") not in s_low:
                issues.append(f"Condition/exception omission: cited evidence contains conditional qualifier absent from assertion ('{a_clean[:90]}').")

        # 4. Subject / Substantive lexical overlap (rejects unsupported qualitative claims / wrong subject)
        a_stems = cls._stem_tokens(a_body)
        s_stems = cls._stem_tokens(s_low)
        if len(a_stems) >= 2 and s_stems:
            shared = a_stems & s_stems
            overlap_ratio = len(shared) / len(a_stems)
            if len(shared) == 0 or overlap_ratio < 0.25:
                issues.append(
                    f"Unsupported qualitative assertion: low evidence overlap ({len(shared)}/{len(a_stems)} terms) for '{a_clean[:90]}'."
                )
        return issues

    @classmethod
    def verify_statement_mutation(
        cls,
        original_text: str,
        rewritten_text: str,
        required_modality: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Guarantees semantic preservation between deterministic and rephrased statements:
        1. Negation/Polarity Invariance (rejects flips: 'is required' <-> 'is not required').
        2. Modality Invariance (rejects 'may' -> 'must', or 'must' -> 'optional').
        3. Numeric Entity Invariance (all original numbers/durations/amounts must persist).
        4. Citation Invariance (all original [Source X] references must persist).
        Returns: (is_safe, rejection_reason)
        """
        if not rewritten_text or len(rewritten_text.strip()) < 8:
            return False, "rewritten_statement_empty_or_too_short"

        orig_clean = re.sub(r"\s+", " ", original_text).strip()
        rewr_clean = re.sub(r"\s+", " ", rewritten_text).strip()

        orig_lower = orig_clean.lower()
        rewr_lower = rewr_clean.lower()

        # 1. Negation & Polarity Invariance
        neg_patterns = [
            r"\bnot\b", r"\bcannot\b", r"\bnever\b", r"\bneither\b", r"\bnor\b",
            r"\bprohibited\b", r"\bunauthorized\b", r"\bforbidden\b", r"\bdisallowed\b",
            r"\bdoes not\b", r"\bdo not\b", r"\bshall not\b", r"\bwill not\b",
            r"\bin no event\b", r"\bno license\b", r"\bno refund\b", r"\bwithout\b",
            r"\bnon-refundable\b", r"\bnon-transferable\b"
        ]

        def count_negatives(text: str) -> int:
            return sum(len(re.findall(p, text)) for p in neg_patterns)

        orig_negs = count_negatives(orig_lower)
        rewr_negs = count_negatives(rewr_lower)

        # If original has zero negation, but rewrite adds negation (e.g. "approval is required" -> "approval is not required")
        if orig_negs == 0 and rewr_negs > 0:
            return False, "polarity_flip_negation_introduced: rewrite added negation where original had none"

        # If original had negative prohibition/qualification, but rewrite dropped it
        if orig_negs > 0 and rewr_negs == 0:
            return False, "polarity_flip_negation_dropped: rewrite lost negative restriction"

        # 2. Modality Invariance
        if required_modality:
            mod_upper = required_modality.upper()
            if mod_upper == "MUST":
                if any(k in rewr_lower for k in ["optional", "at discretion"]) and not any(k in orig_lower for k in ["optional", "at discretion"]):
                    return False, "modality_mutation: changed obligation (MUST) to optional"
            elif mod_upper == "MAY":
                if any(k in rewr_lower for k in ["must", "shall", "mandatory", "is required to"]) and not any(k in orig_lower for k in ["must", "shall", "mandatory", "required"]):
                    return False, "modality_mutation: changed permission (MAY) to mandatory obligation (MUST)"

        # 3. Numeric Entity Invariance
        orig_entities = cls.NUMERIC_ENTITY_PATTERN.findall(orig_clean)
        for entity in orig_entities:
            clean_ent = entity.strip().lower()
            num_only = re.sub(r"[^\d.]", "", clean_ent)
            if num_only and num_only not in rewr_lower:
                return False, f"numeric_mutation: original numeric value '{entity}' missing from rewritten statement"

        # 4. Citation Invariance
        orig_citations = cls.SOURCE_PATTERN.findall(orig_clean)
        rewr_citations = cls.SOURCE_PATTERN.findall(rewr_clean)
        for oc in orig_citations:
            if oc not in rewr_citations:
                return False, f"citation_mutation: original citation [Source {oc}] omitted from rewrite"

        # 5. Temporal Preposition Invariance
        bounded_preps = [r"\bwithin\b", r"\bprior to\b", r"\bbefore\b", r"\bduring\b"]
        unbounded_preps = [r"\bafter\b", r"\bfollowing\b", r"\bsubsequent to\b"]

        for bp in bounded_preps:
            clean_bp = bp.replace(r"\b", "")
            if re.search(bp, orig_lower) and not any(re.search(up, orig_lower) for up in unbounded_preps):
                if any(re.search(up, rewr_lower) for up in unbounded_preps) and not re.search(bp, rewr_lower):
                    return False, f"temporal_mutation: bounded window '{clean_bp}' mutated to delayed/unbounded preposition"

        for up in unbounded_preps:
            clean_up = up.replace(r"\b", "")
            if re.search(up, orig_lower) and not any(re.search(bp, orig_lower) for bp in bounded_preps):
                if any(re.search(bp, rewr_lower) for bp in bounded_preps) and not re.search(up, rewr_lower):
                    return False, f"temporal_mutation: delayed condition '{clean_up}' mutated to bounded preposition"

        # 6. Conditional Qualification Invariance
        conditional_qualifiers = [
            "unless otherwise agreed",
            "subject to prior written consent",
            "except as provided",
            "save for",
            "unless agreed",
        ]
        for qual in conditional_qualifiers:
            if qual in orig_lower and qual not in rewr_lower:
                root_word = qual.split()[0]
                if root_word not in rewr_lower:
                    return False, f"conditional_qualification_dropped: material qualification '{qual}' omitted from rewrite"

        # 7. Logical Conjunction Weakening (AND -> OR)
        if ("both " in orig_lower or " and " in orig_lower) and " or " not in orig_lower:
            if " or " in rewr_lower and " and " not in rewr_lower:
                return False, "logical_weakening_mutation: mandatory conjunction (AND) weakened to disjunction (OR)"

        return True, None

    @classmethod
    def build_application_abstention(
        cls,
        status: str = "NO_VERIFIED_RULE",
        reason: Optional[str] = None,
    ) -> AnswerVerificationResult:
        """Constructs a structured result for server-controlled abstentions.

        Abstentions are NEVER marked as verified factual answers (is_verified=False)
        and MUST only be invoked by trusted server evidence-evaluation logic, never
        from natural-language phrase matching on provider output.
        """
        safe_status = status if status in ("NO_VERIFIED_RULE", "CLARIFICATION_NEEDED", "ABSTAINED") else "NO_VERIFIED_RULE"
        warnings = [reason] if reason else []
        return AnswerVerificationResult(
            is_verified=False,
            verification_status=safe_status,
            grounding_score=0.0,
            cited_source_indices=[],
            invalid_source_indices=[],
            unverified_numbers=[],
            hallucination_warnings=warnings,
            disputed_conflict_flagged=False,
            is_abstention=True,
        )

    @classmethod
    def verify(
        cls,
        synthesized_answer: str,
        citations: list[dict[str, Any]],
        has_conflicts: bool = False,
        mode: str = "document_qa",
        evaluated_action: Optional[str] = None,
    ) -> AnswerVerificationResult:
        """Validates synthesized factual output strictly against retrieved citations.

        Natural-language text (including abstention phrases) can NEVER authorize
        verified status or bypass citation validation. Server-controlled abstentions
        must be produced via `build_application_abstention()` after evidence checks.
        """
        if not synthesized_answer or not synthesized_answer.strip():
            return AnswerVerificationResult(
                is_verified=False,
                verification_status="UNVERIFIED",
                grounding_score=0.0,
                hallucination_warnings=["Synthesized answer is empty."],
            )

        num_citations = len(citations)
        warnings: list[str] = []

        # 1. Parse all [Source X] references
        raw_matches = cls.SOURCE_PATTERN.findall(synthesized_answer)
        cited_indices = sorted(list({int(m) for m in raw_matches if m.isdigit()}))

        valid_indices = []
        invalid_indices = []
        for idx in cited_indices:
            if 1 <= idx <= num_citations:
                valid_indices.append(idx)
            else:
                invalid_indices.append(idx)

        if invalid_indices:
            warnings.append(
                f"Answer references non-existent sources: {invalid_indices} (only {num_citations} sources available)."
            )

        # 2. Fail closed: zero supporting citations can NEVER be marked VERIFIED
        if mode == "document_qa" and num_citations == 0:
            return AnswerVerificationResult(
                is_verified=False,
                verification_status="UNVERIFIED",
                grounding_score=0.0,
                cited_source_indices=[],
                invalid_source_indices=invalid_indices,
                unverified_numbers=[],
                hallucination_warnings=warnings + ["Answer has zero supporting verified citations."],
                disputed_conflict_flagged=has_conflicts,
            )

        # 2b. Require inline citation markers when citations exist in Document Q&A
        if mode == "document_qa" and num_citations > 0 and not valid_indices:
            warnings.append(
                "Answer contains statements without inline citation markers [Source X]."
            )

        # 3. Validate numerical/entity assertions strictly against the CITED passages
        # (never against unrelated uncited retrieved evidence).
        cited_evidence_corpus = []
        for idx in valid_indices:
            c = citations[idx - 1]
            cited_evidence_corpus.append(str(c.get("claim_text", "")))
            cited_evidence_corpus.append(str(c.get("verbatim_evidence", "")))
            cited_evidence_corpus.append(str(c.get("evidence_span", "")))
            evidence = c.get("evidence")
            if isinstance(evidence, dict):
                cited_evidence_corpus.append(str(evidence.get("verbatim_quote", "")))
                cited_evidence_corpus.append(str(evidence.get("clause_text", "")))
            elif isinstance(evidence, str):
                cited_evidence_corpus.append(evidence)

        cited_text_block = " ".join(cited_evidence_corpus).lower()
        unverified_numbers: list[str] = []

        # 4. Numerical and Entity Groundedness Check (strictly per cited evidence)
        # In server-controlled action_evaluation mode, ONLY the exact caller-supplied
        # evaluated_action echoed in the server header may be excluded — never arbitrary
        # text matching "**Evaluated Action:**", and never in document_qa mode.
        entity_check_text = synthesized_answer
        if (
            mode == "action_evaluation"
            and evaluated_action
            and not cls.SOURCE_PATTERN.search(evaluated_action)
        ):
            literal_header = f"**Evaluated Action:** {evaluated_action}"
            if literal_header in synthesized_answer:
                entity_check_text = synthesized_answer.replace(literal_header, "", 1)
        answer_entities = cls.NUMERIC_ENTITY_PATTERN.findall(entity_check_text)

        for entity in answer_entities:
            clean_entity = entity.strip().lower()
            clean_entity_norm = re.sub(r"\s+", " ", clean_entity)
            if clean_entity_norm not in cited_text_block:
                numeric_only = re.sub(r"[^\d.]", "", clean_entity_norm)
                unit_match = re.search(r"(\$|%|percent|days|hours|minutes|seconds|months|years|port|users|seats|retries|dollars|usd)", clean_entity_norm)
                if unit_match:
                    # Require both exact number AND compatible unit/currency in cited passage
                    unit_tok = unit_match.group(1)
                    if not (numeric_only and re.search(rf"(?<!\d){re.escape(numeric_only)}(?!\d)", cited_text_block) and unit_tok in cited_text_block):
                        unverified_numbers.append(entity)
                elif not (numeric_only and re.search(rf"(?<!\d){re.escape(numeric_only)}(?!\d)", cited_text_block)):
                    unverified_numbers.append(entity)

        if unverified_numbers:
            warnings.append(
                f"Found unverified numerical/quantity assertions not present in evidence: {', '.join(unverified_numbers)}"
            )

        # 4b. Claim-level semantic consistency checks (IA-01).
        # Deterministic checks fail closed on polarity flips, modality reversals,
        # dropped conditions/exceptions, wrong-source numeric/entity association,
        # unsupported qualitative claims, and uncited normative assertions.
        # Note: deterministic checks are NOT a substitute for calibrated NLI entailment
        # on subtle adversarial paraphrases.
        semantic_issues: list[str] = []
        if mode == "document_qa" and num_citations > 0:
            for assertion in cls._split_material_assertions(entity_check_text):
                a_src_nums = sorted({int(m) for m in cls.SOURCE_PATTERN.findall(assertion) if m.isdigit()})
                a_valid_nums = [n for n in a_src_nums if 1 <= n <= num_citations]
                if a_valid_nums:
                    per_claim_corpus = " ".join(cls._citation_text(citations[n - 1]) for n in a_valid_nums).lower()
                    # Check numeric entities strictly against THIS assertion's own cited source(s)
                    for ent in cls.NUMERIC_ENTITY_PATTERN.findall(assertion):
                        ce = re.sub(r"\s+", " ", ent.strip().lower())
                        num_only = re.sub(r"[^\d.]", "", ce)
                        unit_m = re.search(r"(\$|%|percent|days|hours|minutes|seconds|months|years|port|users|seats|retries|dollars|usd)", ce)
                        if ce not in per_claim_corpus:
                            ok_match = False
                            if num_only and re.search(rf"(?<!\d){re.escape(num_only)}(?!\d)", per_claim_corpus):
                                ok_match = (unit_m is None) or (unit_m.group(1) in per_claim_corpus)
                            if not ok_match and ent not in unverified_numbers:
                                unverified_numbers.append(ent)
                                semantic_issues.append(
                                    f"Citation association mismatch: '{ent}' is not supported by its cited source(s) {a_valid_nums}."
                                )
                    semantic_issues.extend(cls._check_assertion_against_text(assertion, per_claim_corpus))
                else:
                    # Uncited line in document_qa: allow exact verbatim substrings of cited passages
                    # (e.g., server-rendered Conditions & Exceptions extracted from verified claims)
                    # and non-normative background lacking modals/negations/numbers; otherwise fail closed.
                    a_stripped = re.sub(r"^(?:\*\*Condition:\*\*|\*\*Exception:\*\*)\s*", "", assertion).strip()
                    a_low = re.sub(r"\*\*|\*|`", "", a_stripped).lower().strip('". ')
                    is_verbatim_from_cited = bool(a_low) and (a_low in cited_text_block)
                    has_normative_or_num = bool(
                        cls._OBLIGATION_RE.search(a_low)
                        or cls._PERMISSION_RE.search(a_low)
                        or cls._NEGATION_RE.search(a_low)
                        or cls.NUMERIC_ENTITY_PATTERN.search(a_low)
                    )
                    if has_normative_or_num and not is_verbatim_from_cited:
                        semantic_issues.append(
                            f"Uncited material assertion: '{a_stripped[:90]}' lacks an inline [Source X] citation."
                        )

        if semantic_issues:
            warnings.extend(semantic_issues)

        # 5. Conflict Acknowledgment Check
        disputed_conflict_flagged = False
        if has_conflicts:
            lower_ans = synthesized_answer.lower()
            dispute_keywords = ["conflict", "dispute", "contradict", "discrepancy", "diverg", "differ", "warning"]
            disputed_conflict_flagged = any(k in lower_ans for k in dispute_keywords)
            if not disputed_conflict_flagged:
                warnings.append(
                    "Retrieved evidence contains active policy conflicts, but the synthesized answer did not highlight this discrepancy."
                )

        # 6. Compute Grounding Score (0.0 to 1.0)
        score = 1.0
        if invalid_indices:
            score -= 0.35 * min(len(invalid_indices), 2)
        if mode == "document_qa" and num_citations > 0 and not valid_indices:
            score -= 0.30
        if unverified_numbers:
            score -= 0.25 * min(len(unverified_numbers), 3)
        if semantic_issues:
            score -= 0.25 * min(len(semantic_issues), 3)
        if has_conflicts and not disputed_conflict_flagged:
            score -= 0.25
        score = max(0.0, min(1.0, score))

        # 7. Determine Final Verification Status (STRICT FAIL-CLOSED)
        # PARTIALLY_GROUNDED can NEVER return is_verified=True.
        # Only fully supported answers with zero unverified numbers, zero semantic
        # mismatches, zero invalid citations, and valid inline markers may return is_verified=True.
        if invalid_indices:
            status = "CITATION_MISMATCH"
            is_verified = False
        elif unverified_numbers or semantic_issues:
            status = "PARTIALLY_GROUNDED"
            is_verified = False
        elif not valid_indices and num_citations > 0 and mode == "document_qa":
            status = "PARTIALLY_GROUNDED"
            is_verified = False
        elif has_conflicts and not disputed_conflict_flagged:
            status = "PARTIALLY_GROUNDED"
            is_verified = False
        elif score >= 0.80:
            status = "VERIFIED"
            is_verified = True
        elif score >= 0.50:
            status = "PARTIALLY_GROUNDED"
            is_verified = False
        else:
            status = "UNVERIFIED"
            is_verified = False

        return AnswerVerificationResult(
            is_verified=is_verified,
            verification_status=status,
            grounding_score=score,
            cited_source_indices=valid_indices,
            invalid_source_indices=invalid_indices,
            unverified_numbers=unverified_numbers,
            hallucination_warnings=warnings,
            disputed_conflict_flagged=disputed_conflict_flagged,
        )
