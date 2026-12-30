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


@dataclass(frozen=True)
class CitationProvenance:
    """Authoritative server-derived provenance for a single cited source."""
    source_index: int
    source_title: str
    section: Optional[str] = None
    trust_score: Optional[float] = None
    certification_tier: Optional[str] = None


@dataclass(frozen=True)
class VerificationContext:
    """Authoritative server-side context binding metadata lines to actual state.

    When absent (None) or when source_origin is not a trusted server origin, NO
    factual metadata line (verdict, conflict classification/severity, workspace/scope,
    trust footnote/attribution, audit ID, risk level, verification status telemetry,
    or preferred/backing source) may be exempted by template syntax alone.
    """
    source_origin: str = "untrusted_candidate"  # "server_contract" | "server_decision" | "untrusted_candidate"
    workspace_id: Optional[str] = None
    expected_decision: Optional[str] = None
    expected_risk_level: Optional[str] = None
    expected_audit_id: Optional[str] = None
    expected_preferred_source: Optional[str] = None
    expected_conflict_type: Optional[str] = None
    expected_conflict_severity: Optional[str] = None
    expected_scope_label: Optional[str] = None
    expected_verification_status: Optional[str] = None
    expected_claim_count: Optional[int] = None
    expected_grounding_pct: Optional[int] = None
    expected_temporal_validity: Optional[str] = None
    citation_provenance: tuple[CitationProvenance, ...] = ()
    # Exact server-generated deterministic lines (never LLM output) bound explicitly
    # by server orchestration to this verification context.
    trusted_process_lines: frozenset[str] = frozenset()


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
    # Extracts amounts ($500, €100, £250, ₹5000), ISO/written dates, quarters, percentages, durations, ports
    NUMERIC_ENTITY_PATTERN = re.compile(
        r"(?:[$€£₹]\s*\d+(?:,\d{3})*(?:\.\d+)?"
        r"|\b\d{4}-\d{2}-\d{2}\b"
        r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{1,2},?\s+\d{4}\b"
        r"|\b\d{1,2}\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{4}\b"
        r"|\bQ[1-4]\s+\d{4}\b"
        r"|\b\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|percent|days|hours|minutes|seconds|months|years|port|users|seats|retries|dollars|usd|euros?|eur|pounds?|gbp|rupees?|inr)\b)",
        re.IGNORECASE,
    )
    _UNIT_ALIASES = {
        "$": ("$", "usd", "dollar"),
        "usd": ("$", "usd", "dollar"),
        "dollar": ("$", "usd", "dollar"),
        "dollars": ("$", "usd", "dollar"),
        "€": ("€", "eur", "euro"),
        "eur": ("€", "eur", "euro"),
        "euro": ("€", "eur", "euro"),
        "euros": ("€", "eur", "euro"),
        "£": ("£", "gbp", "pound"),
        "gbp": ("£", "gbp", "pound"),
        "pound": ("£", "gbp", "pound"),
        "pounds": ("£", "gbp", "pound"),
        "₹": ("₹", "inr", "rupee"),
        "inr": ("₹", "inr", "rupee"),
        "rupee": ("₹", "inr", "rupee"),
        "rupees": ("₹", "inr", "rupee"),
        "%": ("%", "percent"),
        "percent": ("%", "percent"),
    }
    _UNIT_MATCH_RE = re.compile(
        r"([$€£₹%]|\b(?:percent|days|hours|minutes|seconds|months|years|port|users|seats|retries|dollars?|usd|euros?|eur|pounds?|gbp|rupees?|inr)\b)",
        re.IGNORECASE,
    )

    @classmethod
    def _entity_supported_in_text(cls, entity: str, text_block: str) -> bool:
        """Strictly verifies that a numeric, currency, or date entity is present in cited evidence."""
        clean_entity_norm = re.sub(r"\s+", " ", entity.strip().lower())
        if not clean_entity_norm:
            return True
        hay = re.sub(r"\s+", " ", (text_block or "").lower())
        if clean_entity_norm in hay:
            return True
        # Dates (ISO, written, quarter) must match literally (normalized whitespace/comma)
        if re.match(r"^\d{4}-\d{2}-\d{2}$", clean_entity_norm) or re.match(r"^q[1-4]\s+\d{4}$", clean_entity_norm):
            return False
        if re.match(r"^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", clean_entity_norm) or re.match(r"^\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", clean_entity_norm):
            return clean_entity_norm.replace(",", "") in hay.replace(",", "")
        # Normalize thousands separators for numeric comparison
        numeric_match = re.search(r"\d+(?:,\d{3})*(?:\.\d+)?", clean_entity_norm)
        numeric_only = numeric_match.group(0).replace(",", "") if numeric_match else ""
        if not numeric_only:
            return False
        hay_no_commas = re.sub(r"(\d),(\d{3})", r"\1\2", hay)
        hay_no_commas = re.sub(r"(\d),(\d{3})", r"\1\2", hay_no_commas)
        unit_match = cls._UNIT_MATCH_RE.search(clean_entity_norm)
        if not unit_match:
            return bool(re.search(rf"(?<!\d){re.escape(numeric_only)}(?!\d)", hay_no_commas))
        unit_tok = unit_match.group(1).lower()
        accepted_units = cls._UNIT_ALIASES.get(unit_tok, (unit_tok,))
        # Require the exact number paired closely with a compatible currency/unit token
        unit_alt = "|".join(re.escape(u) for u in accepted_units)
        pair_before = rf"(?:{unit_alt})\s*{re.escape(numeric_only)}(?!\d)"
        pair_after = rf"(?<!\d){re.escape(numeric_only)}\s*(?:{unit_alt})"
        return bool(re.search(pair_before, hay_no_commas) or re.search(pair_after, hay_no_commas))
    _NEGATION_RE = re.compile(
        r"\b(?:not|cannot|can't|never|neither|nor|prohibited|unauthorized|forbidden|disallowed|won't|don't|doesn't|shall not|will not|does not|do not|may not|must not|no refund|no reimbursement|no license|no longer|not reimbursed|not eligible|ineligible|barred|denied|excluded|in no event|not permitted|not allowed)\b",
        re.IGNORECASE,
    )
    _PROHIBITION_RE = re.compile(
        r"\b(?:prohibited|forbidden|not permitted|not allowed|may not|must not|shall not|cannot|can't|not eligible|ineligible|disallowed|unauthorized|barred|no reimbursement|not reimbursed|no refund|denied|excluded)\b",
        re.IGNORECASE,
    )
    _OBLIGATION_RE = re.compile(
        r"\b(?:must|shall|mandatory|obligated|is required to|are required to|required to|require[sd]?|must always|must be|shall be|are entitled to|is entitled to|entitled to|guaranteed|is guaranteed|are guaranteed|will automatically|automatically receive|automatically reimbursed|fixed reimbursement|fixed payment|fixed amount|flat rate|flat reimbursement|will receive|will be paid|must be paid|must be reimbursed)\b",
        re.IGNORECASE,
    )
    _PERMISSION_RE = re.compile(
        r"\b(?:may|optional|permitted(?: to)?|is permitted|are permitted|allowed(?: to)?|can claim|may claim|may request|eligible to|eligible for|at discretion|discretionary)\b",
        re.IGNORECASE,
    )
    _CONDITION_RE = re.compile(
        r"\b(?:unless|except|only if|only when|whenever|provided that|subject to|conditioned on|contingent upon|requires approval|pending approval|with approval|upon approval|if approved)\b",
        re.IGNORECASE,
    )
    _BOUND_UPPER_RE = re.compile(
        r"\b(?:limit|cap|capped at|maximum|max|up to|at most|no more than|not exceed|not to exceed|exceeding|ceiling|allowance|budget)\b",
        re.IGNORECASE,
    )
    _BOUND_LOWER_RE = re.compile(
        r"\b(?:minimum|min|at least|no less than|floor|minimum of)\b",
        re.IGNORECASE,
    )
    _BOUND_EXACT_RE = re.compile(
        r"\b(?:fixed|exact|exactly|flat rate|flat amount|flat fee|guaranteed|lump sum|entitled to)\b",
        re.IGNORECASE,
    )
    _HISTORICAL_RE = re.compile(
        r"\b(?:was|were|previously|formerly|used to|legacy|expired|superseded)\b",
        re.IGNORECASE,
    )
    _CURRENT_RE = re.compile(
        r"\b(?:is|are|current|currently|now|presently|today|effective now|remains)\b",
        re.IGNORECASE,
    )
    _YEAR_MARKER_RE = re.compile(r"\bin\s+((?:19|20)\d{2})\b", re.IGNORECASE)
    _UNSUPPORTED_MODIFIERS = frozenset({
        "automatic", "automatically", "advance", "cash", "bonus", "guaranteed",
        "unconditional", "unlimited", "forever", "permanent", "immediate", "immediately",
        "fixed", "flat", "lump",
    })
    _CANON_SYNONYMS = {
        "cap": "limit",
        "ceiling": "limit",
        "max": "limit",
        "maximum": "limit",
        "exceed": "exceed",
        "over": "exceed",
        "above": "exceed",
        "sign": "approve",
        "approval": "approve",
        "approv": "approve",
        "authoriz": "approve",
        "authorization": "approve",
        "review": "approve",
        "reimburs": "reimburse",
        "reimbursement": "reimburse",
        "eligibl": "eligible",
        "eligibility": "eligible",
        "qualifi": "eligible",
        "allow": "permit",
        "permit": "permit",
        "permitt": "permit",
        "requir": "require",
        "mandatory": "require",
        "request": "request",
        "submit": "request",
        "initiat": "request",
        "claim": "request",
        "window": "window",
        "period": "window",
        "defectiv": "defective",
        "faulty": "defective",
        "damag": "defective",
        "entitl": "entitle",
        "credit": "credit",
        "refund": "refund",
    }
    _ROLE_GROUPS = {
        "employee": "employee",
        "staff": "employee",
        "worker": "employee",
        "contractor": "contractor",
        "freelancer": "contractor",
        "executive": "executive",
        "officer": "executive",
        "director": "executive",
        "president": "executive",
        "vice": "executive",
        "intern": "intern",
        "trainee": "intern",
        "student": "intern",
        "vendor": "vendor",
        "supplier": "vendor",
        "partner": "partner",
        "reseller": "partner",
        "admin": "admin",
        "administrator": "admin",
        "manager": "manager",
        "supervisor": "manager",
        "customer": "customer",
        "client": "customer",
        "buyer": "customer",
    }
    _PRIVILEGED_OR_DISTINCT_GROUPS = frozenset({
        "contractor", "executive", "intern", "vendor", "partner", "admin", "manager",
    })
    _STOPWORDS = frozenset({
        "the", "and", "for", "that", "this", "with", "from", "into", "over", "under", "about",
        "upon", "have", "has", "had", "were", "was", "are", "is", "be", "been", "being", "will",
        "shall", "may", "can", "must", "should", "would", "could", "also", "only", "such", "any",
        "all", "each", "both", "other", "than", "then", "when", "where", "which", "while", "what",
        "your", "our", "their", "its", "they", "them", "who", "whom", "based", "authorized",
        "evidence", "reviewed", "additionally", "policy", "source", "rule", "operative", "supporting",
        "claim", "claims", "verified", "according", "section", "context", "note", "background",
        "explanatory", "does", "establish", "independent", "obligation", "not", "without", "per",
        "standard", "amount", "amounts", "before", "after", "however", "there", "these", "those",
        "would", "within", "between",
    })

    @classmethod
    def _stem_tokens(cls, text: str) -> set[str]:
        raw = re.findall(r"[a-z]{3,}", (text or "").lower())
        stems: set[str] = set()
        for tok in raw:
            if tok in cls._STOPWORDS:
                continue
            if tok in cls._CANON_SYNONYMS:
                stems.add(cls._CANON_SYNONYMS[tok])
                continue
            if tok in ("ceo", "cfo", "cto", "mfa", "ssh", "vpn"):
                stems.add(tok)
                continue
            if len(tok) < 4:
                continue
            stem = re.sub(r"(?:ations|ation|ments|ment|ness|able|ible|ingly|edly|ies|ing|ed|es|s)$", "", tok)
            if len(stem) >= 3 and stem not in cls._STOPWORDS:
                stems.add(cls._CANON_SYNONYMS.get(stem, stem))
        return stems

    @classmethod
    def _extract_role_groups(cls, text: str) -> set[str]:
        groups: set[str] = set()
        for tok in re.findall(r"[a-z]{3,}", (text or "").lower()):
            candidates = [tok]
            if tok.endswith("s"):
                candidates.append(tok[:-1])
            if tok.endswith("es") and len(tok) > 4:
                candidates.append(tok[:-2])
            for cand in candidates:
                grp = cls._ROLE_GROUPS.get(cand)
                if grp:
                    groups.add(grp)
                    break
        return groups

    @staticmethod
    def _citation_text(citation: dict[str, Any]) -> str:
        raw_parts = [
            str(citation.get("claim_text", "")),
            str(citation.get("verbatim_evidence", "")),
            str(citation.get("evidence_span", "")),
        ]
        evidence = citation.get("evidence")
        if isinstance(evidence, dict):
            raw_parts.append(str(evidence.get("verbatim_quote", "")))
            raw_parts.append(str(evidence.get("clause_text", "")))
            raw_parts.append(str(evidence.get("text_span", "")))
        elif isinstance(evidence, list):
            for ev in evidence:
                if isinstance(ev, dict):
                    raw_parts.append(str(ev.get("verbatim_quote", "")))
                    raw_parts.append(str(ev.get("clause_text", "")))
                    raw_parts.append(str(ev.get("text_span", "")))
                elif isinstance(ev, str):
                    raw_parts.append(ev)
        elif isinstance(evidence, str):
            raw_parts.append(evidence)
        # Deduplicate identical snippets (e.g. verbatim_evidence == claim_text) to avoid double-counting amounts.
        seen: set[str] = set()
        parts: list[str] = []
        for p in raw_parts:
            ps = p.strip()
            if not ps:
                continue
            key = re.sub(r"\s+", " ", ps.lower())
            if key not in seen:
                seen.add(key)
                parts.append(ps)
        return " ".join(parts).strip()

    # Explicit segment dispositions (fail-closed default: UNSUPPORTED_OR_INDETERMINATE).
    DISPOSITION_SUPPORTED_FACTUAL = "SUPPORTED_FACTUAL"
    DISPOSITION_EXACT_STRUCTURAL = "EXACT_STRUCTURAL"
    DISPOSITION_TRUSTED_METADATA = "TRUSTED_METADATA"
    DISPOSITION_UNSUPPORTED = "UNSUPPORTED_OR_INDETERMINATE"

    _UNIVERSAL_SCOPE_RE = re.compile(
        r"\b(?:all\s+(?:employees|staff|personnel|users|roles|workers|members|teams|departments|contractors)"
        r"|everyone|every\s+(?:employee|user|role|person|member|worker)"
        r"|company-?wide|organization-?wide|org-?wide|enterprise-?wide"
        r"|across\s+all\s+roles|regardless\s+of\s+role)\b",
        re.IGNORECASE,
    )
    _EXACT_STRUCTURAL_LABELS = frozenset({
        "decision governance verdict",
        "policy findings",
        "policy findings & entitlements",
        "recommended action",
        "recommended next action",
        "verified operative claims",
        "governance audit id",
        "status",
        "scope",
        "conflict classification",
        "conditions & exceptions",
        "bottom-line answer",
        "bottom-line operative rule",
        "required operational steps",
        "comparative rule analysis",
        "policy pathway analysis",
        "operative requirements & policy meaning",
        "conditions, prerequisites & exceptions",
        "governance precedence & regulatory context",
        "supporting context (non-normative)",
        "policy pathways & conflict audit",
        "unanswered query parameters",
        "clarification needed",
        "for example",
        "what i need",
        "action",
        "evaluated action",
        "risk assessment",
        "verification status",
        "path a",
        "path b",
        "condition",
        "exception",
        "note",
        "no policy determination made",
        "no policy determination made. no action taken",
        "explanatory background only; does not establish an independent rule or obligation",
        "additional uncited section text is available in the source document (not quoted here as an operative rule)",
    })
    _HEADING_PREFIX_RE = re.compile(
        r"^(?:"
        r"recommended\s+(?:next\s+)?action"
        r"|policy\s+findings(?:\s*&\s*entitlements)?"
        r"|decision\s+governance\s+verdict"
        r"|verified\s+operative\s+claims"
        r"|governance\s+audit\s+id"
        r"|conflict\s+classification"
        r"|verification\s+status"
        r"|conditions\s*&\s*exceptions"
        r"|supporting\s+context\s*\(non-normative\)"
        r"|policy\s+pathways\s*&\s*conflict\s+audit"
        r"|unanswered\s+query\s+parameters"
        r"|bottom-line\s+answer"
        r"|bottom-line\s+operative\s+rule"
        r"|required\s+operational\s+steps"
        r"|comparative\s+rule\s+analysis"
        r"|policy\s+pathway\s+analysis"
        r"|operative\s+requirements\s*&\s*policy\s+meaning"
        r"|conditions,\s*prerequisites\s*&\s*exceptions"
        r"|governance\s+precedence\s*&\s*regulatory\s+context"
        r"|evaluated\s+action"
        r"|risk\s+assessment"
        r"|clarification\s+needed"
        r"|what\s+i\s+need"
        r"|for\s+example"
        r"|path\s+[ab](?:\s*\([^)]+\))?"
        r"|status"
        r"|scope"
        r"|action"
        r"|condition"
        r"|exception"
        r"|note"
        r")\s*:\s*",
        re.IGNORECASE,
    )
    _TRUST_FOOTNOTE_RE = re.compile(
        r"^\*\((.+?)(?:\s*•\s*§([^•]+))?\s*•\s*trust:\s*(\d+\.\d{2})\s*•\s*([A-Z][A-Z0-9_]+)\)\*$",
        re.IGNORECASE,
    )
    _SECTION_CONTEXT_HDR_RE = re.compile(
        r"^\[!note\]\s*section\s+context\s*\((?:§([^•]+)\s*•\s*)?([^)]+)\)$",
        re.IGNORECASE,
    )
    _SOURCE_ATTR_META_RE = re.compile(
        r"^source\s+attribution:\s*(.+?)(?:\s*(?:§\s*([^()]+)|\(([^)]+)\)))?\s*\(trust\s+score\s+(\d+\.\d{2})\)\s*\[source\s+(\d+)\]\.?$",
        re.IGNORECASE,
    )
    _VERIF_STATUS_META_RE = re.compile(
        r"^verification\s+status:\s*`?(VERIFIED|PARTIALLY_GROUNDED|CITATION_MISMATCH|UNVERIFIED|NO_VERIFIED_RULE|CLARIFICATION_NEEDED|ABSTAINED|DISPUTED)`?\s*•\s*grounding:\s*`?(\d+)\s+certified\s+operative\s+claims?\s*\((\d+)%\)`?\s*•\s*temporal\s+validity:\s*`?([a-z0-9_ -]+)`?$",
        re.IGNORECASE,
    )
    _AUDIT_ID_META_RE = re.compile(
        r"^governance\s+audit\s+id:\s*`?([a-z0-9_-]{4,64})`?\s*•\s*risk\s+assessment:\s*(LOW|MEDIUM|HIGH|CRITICAL)\.?$",
        re.IGNORECASE,
    )
    _VERDICT_LABEL_ONLY_RE = re.compile(
        r"^decision\s+governance\s+verdict:\s*(allow|block|review|require_review|clarify)\.?$",
        re.IGNORECASE,
    )
    _CONFLICT_CLASS_META_RE = re.compile(
        r"^conflict\s+classification:\s*`?(CONTEXT_DEPENDENT|DIRECT_CONTRADICTION|NEEDS_SOURCE_CLARIFICATION)`?\s+\((LOW|MEDIUM|HIGH|CRITICAL)\s+Severity\)\.?$",
        re.IGNORECASE,
    )
    _LEADING_DECOR_RE = re.compile(r"^(?:(?:#{1,6}\s+)|(?:[•\-*>]\s+(?:\[[ x]\]\s*)?)|(?:[🔒🛡️📜⚖️📖🔀⚠️💬]+\s*))+")
    _MONETARY_NORM_RE = re.compile(
        r"(?:([$€£₹])\s*(\d+(?:,\d{3})*(?:\.\d+)?)|(\d+(?:,\d{3})*(?:\.\d+)?)\s*(dollars?|usd|euros?|eur|pounds?|gbp|rupees?|inr|%|\bpercent\b|\bdays?\b|\bhours?\b|\bminutes?\b|\bmonths?\b|\byears?\b))",
        re.IGNORECASE,
    )

    @classmethod
    def _normalize_unit_key(cls, raw_unit: str) -> str:
        tok = (raw_unit or "").strip().lower()
        for canon_key, aliases in (
            ("usd", ("$", "usd", "dollar", "dollars")),
            ("eur", ("€", "eur", "euro", "euros")),
            ("gbp", ("£", "gbp", "pound", "pounds")),
            ("inr", ("₹", "inr", "rupee", "rupees")),
            ("percent", ("%", "percent")),
            ("day", ("day", "days")),
            ("hour", ("hour", "hours")),
            ("minute", ("minute", "minutes")),
            ("month", ("month", "months")),
            ("year", ("year", "years")),
        ):
            if tok in aliases:
                return canon_key
        return tok

    @classmethod
    def _extract_typed_amounts(cls, text: str) -> list[tuple[str, float]]:
        """Extract normalized (unit_key, numeric_value) pairs for conservative conflict comparison."""
        out: list[tuple[str, float]] = []
        for m in cls._MONETARY_NORM_RE.finditer(text or ""):
            if m.group(1) and m.group(2):
                unit_key = cls._normalize_unit_key(m.group(1))
                val_str = m.group(2).replace(",", "")
            elif m.group(3) and m.group(4):
                unit_key = cls._normalize_unit_key(m.group(4))
                val_str = m.group(3).replace(",", "")
            else:
                continue
            try:
                out.append((unit_key, float(val_str)))
            except ValueError:
                continue
        return out

    @classmethod
    def _extract_proposition_features(cls, text: str) -> dict[str, Any]:
        """Extract conservative structured proposition features for 3-way relationship analysis."""
        low = re.sub(r"\s+", " ", (text or "").lower()).strip()
        no_prohib = cls._PROHIBITION_RE.sub(" ", low)
        roles = cls._extract_role_groups(low)
        # Build topic stems excluding stopwords AND role words (handling plural forms like 'employees'),
        # while preserving 'claim'/'claims' as 'request' for policy-paraphrase comparison.
        topic_stems: set[str] = set()
        for tok in re.findall(r"[a-z]{3,}", low):
            if tok in ("claim", "claims", "submit", "submits", "submitted", "request", "requests"):
                topic_stems.add("request")
                continue
            if tok in cls._ROLE_GROUPS or tok.rstrip("s") in cls._ROLE_GROUPS:
                continue
            if tok.endswith("es") and len(tok) > 4 and tok[:-2] in cls._ROLE_GROUPS:
                continue
            if tok in cls._STOPWORDS:
                continue
            if tok in cls._CANON_SYNONYMS:
                topic_stems.add(cls._CANON_SYNONYMS[tok])
                continue
            if tok in ("ceo", "cfo", "cto", "mfa", "ssh", "vpn"):
                topic_stems.add(tok)
                continue
            if len(tok) < 4:
                continue
            stem = re.sub(r"(?:ations|ation|ments|ment|ness|able|ible|ingly|edly|ies|ing|ed|es|s)$", "", tok)
            if len(stem) >= 3 and stem not in cls._STOPWORDS:
                mapped = cls._CANON_SYNONYMS.get(stem, stem)
                if mapped not in cls._ROLE_GROUPS.values():
                    topic_stems.add(mapped)
        return {
            "raw": low,
            "roles": roles,
            "amounts": cls._extract_typed_amounts(low),
            "has_neg": bool(cls._NEGATION_RE.search(low)),
            "has_prohib": bool(cls._PROHIBITION_RE.search(low)),
            "has_perm": bool(cls._PERMISSION_RE.search(no_prohib)),
            "has_obl": bool(cls._OBLIGATION_RE.search(no_prohib)),
            "has_upper": bool(cls._BOUND_UPPER_RE.search(low)),
            "has_lower": bool(cls._BOUND_LOWER_RE.search(low)),
            "has_exact": bool(cls._BOUND_EXACT_RE.search(low)),
            "has_cond": bool(cls._CONDITION_RE.search(low)),
            "has_hist": bool(cls._HISTORICAL_RE.search(low)),
            "years": set(cls._YEAR_MARKER_RE.findall(low)),
            "replaces_mandatory": bool(re.search(r"\breplaces?\s+(?:mandatory|required)\b", low)),
            "is_universal": bool(cls._UNIVERSAL_SCOPE_RE.search(low)),
            "topic_stems": topic_stems,
        }

    @classmethod
    def _compare_role_scopes(cls, a: dict[str, Any], b: dict[str, Any]) -> str:
        """Conservative 3-way scope comparison: MATCHING / DIFFERENT / UNKNOWN.

        Missing or unrecognized roles are UNKNOWN — NEVER treated as universal applicability.
        """
        a_roles, b_roles = a["roles"], b["roles"]
        a_univ, b_univ = a["is_universal"], b["is_universal"]
        if a_univ and b_univ:
            return "MATCHING"
        if a_univ and b_roles:
            return "MATCHING"
        if b_univ and a_roles:
            return "MATCHING"
        if a_roles and b_roles:
            return "MATCHING" if a_roles == b_roles else "DIFFERENT"
        return "UNKNOWN"

    @classmethod
    def _strip_leading_decor(cls, line: str) -> str:
        """Strip markdown headers, bullets, blockquotes, and decorative emojis repeatedly."""
        s = (line or "").strip()
        while s:
            s_next = cls._LEADING_DECOR_RE.sub("", s).strip()
            if s_next == s:
                break
            s = s_next
        return s

    @staticmethod
    def _norm_meta_line(text: str) -> str:
        s = re.sub(r"\*\*|\*|`", "", (text or "")).strip()
        return re.sub(r"\s+", " ", s).strip().rstrip(".").lower()

    @staticmethod
    def _build_citation_provenance(citations: list[dict[str, Any]], contract: Any = None) -> tuple[CitationProvenance, ...]:
        """Build authoritative per-source provenance entries from server contract/citations."""
        items: list[CitationProvenance] = []
        used = getattr(contract, "verified_claims_used", None) if contract is not None else None
        if used:
            for vc in used:
                items.append(
                    CitationProvenance(
                        source_index=int(getattr(vc, "source_index", 0) or 0),
                        source_title=str(getattr(vc, "document_title", "") or "").strip(),
                        section=(str(getattr(vc, "section")).strip() if getattr(vc, "section", None) else None),
                        trust_score=(float(getattr(vc, "trust_score")) if getattr(vc, "trust_score", None) is not None else None),
                        certification_tier=(str(getattr(vc, "certification_tier")).strip() if getattr(vc, "certification_tier", None) else None),
                    )
                )
        else:
            for c in citations or []:
                items.append(
                    CitationProvenance(
                        source_index=int(c.get("source_index") or 0),
                        source_title=str(c.get("source_title") or "").strip(),
                        section=(str(c["section"]).strip() if c.get("section") else None),
                        trust_score=(float(c["trust_score"]) if c.get("trust_score") is not None else None),
                        certification_tier=(str(c["certification_tier"]).strip() if c.get("certification_tier") else None),
                    )
                )
        return tuple(items)

    @classmethod
    def build_context_from_contract(
        cls,
        contract: Any,
        *,
        citations: list[dict[str, Any]],
        workspace_id: Optional[str] = None,
        has_conflicts: bool = False,
    ) -> VerificationContext:
        """Create an authoritative server_contract VerificationContext from PolicyAnswerContract."""
        scope_obj = getattr(contract, "scope_summary", None)
        ca = getattr(contract, "conflict_analysis", None)
        ans_scope = getattr(contract, "answer_scope", None)
        used = getattr(contract, "verified_claims_used", None) or []
        grounding_val = getattr(contract, "grounding_score", None)
        trusted_lines: set[str] = set()
        if ca is not None:
            for raw in (getattr(ca, "conflict_summary", None), getattr(ca, "recommended_action", None)):
                if isinstance(raw, str) and raw.strip() and "\n" not in raw and not cls.SOURCE_PATTERN.search(raw):
                    trusted_lines.add(cls._norm_meta_line(raw))
        rec_human = getattr(contract, "recommended_human_action", None)
        if isinstance(rec_human, str) and rec_human.strip() and "\n" not in rec_human and not cls.SOURCE_PATTERN.search(rec_human):
            trusted_lines.add(cls._norm_meta_line(rec_human))
        return VerificationContext(
            source_origin="server_contract",
            workspace_id=str(workspace_id) if workspace_id else None,
            expected_conflict_type=(str(getattr(ca, "conflict_type", "")).strip() or None) if (has_conflicts and ca is not None) else None,
            expected_conflict_severity=(str(getattr(ca, "severity", "")).strip() or None) if (has_conflicts and ca is not None) else None,
            expected_scope_label=(str(getattr(scope_obj, "label", "")).strip() or None) if scope_obj is not None else None,
            expected_verification_status=(str(getattr(contract, "verification_status", "")).strip() or None),
            expected_claim_count=len(used),
            expected_grounding_pct=(int(round(float(grounding_val) * 100)) if grounding_val is not None else None),
            expected_temporal_validity=(str(getattr(ans_scope, "temporal_validity", "")).strip() or None) if ans_scope is not None else None,
            citation_provenance=cls._build_citation_provenance(citations, contract=contract),
            trusted_process_lines=frozenset(trusted_lines),
        )

    @classmethod
    def build_context_from_decision(
        cls,
        eval_res: Any,
        *,
        citations: list[dict[str, Any]],
        workspace_id: Optional[str] = None,
        has_conflicts: bool = False,
    ) -> VerificationContext:
        """Create an authoritative server_decision VerificationContext from DecisionEvaluateResponse."""
        trusted_lines: set[str] = set()
        for r in (getattr(eval_res, "reasons", None) or []):
            if isinstance(r, str) and r.strip() and "\n" not in r and not cls.SOURCE_PATTERN.search(r):
                trusted_lines.add(cls._norm_meta_line(r))
        sug = getattr(eval_res, "suggested_action", None)
        if isinstance(sug, str) and sug.strip() and "\n" not in sug and not cls.SOURCE_PATTERN.search(sug):
            trusted_lines.add(cls._norm_meta_line(sug))
        return VerificationContext(
            source_origin="server_decision",
            workspace_id=str(workspace_id) if workspace_id else None,
            expected_decision=(str(getattr(eval_res, "decision", "")).strip() or None),
            expected_risk_level=(str(getattr(eval_res, "risk", "")).strip() or None),
            expected_audit_id=(str(getattr(eval_res, "audit_id", "")).strip() or None),
            expected_preferred_source=(str(getattr(eval_res, "preferred_source", "")).strip() or None) if getattr(eval_res, "preferred_source", None) else None,
            citation_provenance=cls._build_citation_provenance(citations, contract=None),
            trusted_process_lines=frozenset(trusted_lines),
        )

    @classmethod
    def _match_exact_metadata_line(
        cls,
        raw_line: str,
        *,
        cited_source_titles: set[str],
        num_citations: int,
        has_conflicts: bool,
        mode: str,
        verification_context: Optional[VerificationContext] = None,
    ) -> bool:
        """Return True ONLY when a metadata line matches authoritative VerificationContext VALUES.

        Syntax/template matching alone NEVER authorizes any factual metadata line.
        """
        ctx = verification_context
        if ctx is None or ctx.source_origin not in ("server_contract", "server_decision"):
            return False

        s = cls._strip_leading_decor(raw_line)
        if not s:
            return False

        # Build lookup maps from authoritative citation_provenance.
        prov_by_index: dict[int, CitationProvenance] = {
            p.source_index: p for p in ctx.citation_provenance if p.source_index > 0
        }
        prov_by_title: dict[str, list[CitationProvenance]] = {}
        for p in ctx.citation_provenance:
            t_low = p.source_title.strip().lower()
            if t_low:
                prov_by_title.setdefault(t_low, []).append(p)

        # Trust footnote: *(<title> [• §<sec>] • Trust: X.XX • TIER)*
        tm = cls._TRUST_FOOTNOTE_RE.fullmatch(s)
        if tm:
            t_low = tm.group(1).strip().lower()
            sec_val = tm.group(2).strip().lower() if tm.group(2) else None
            score_str = tm.group(3)
            tier_val = tm.group(4).strip().upper()
            for p in prov_by_title.get(t_low, ()):
                p_sec = p.section.strip().lower() if p.section else None
                p_score = f"{p.trust_score:.2f}" if p.trust_score is not None else None
                p_tier = p.certification_tier.strip().upper() if p.certification_tier else None
                if p_sec == sec_val and p_score == score_str and p_tier == tier_val:
                    return True
            return False

        # Section context header: > [!NOTE] Section Context ([§<sec> • ]<title>)
        sm = cls._SECTION_CONTEXT_HDR_RE.fullmatch(s)
        if sm:
            sec_val = sm.group(1).strip().lower() if sm.group(1) else None
            t_low = sm.group(2).strip().lower()
            if t_low not in cited_source_titles:
                return False
            matches = prov_by_title.get(t_low, ())
            if not matches:
                return False
            if sec_val is None:
                return True
            return any((p.section.strip().lower() if p.section else None) == sec_val for p in matches)

        s_unmd = re.sub(r"\*\*|\*", "", s).strip()
        s_plain = re.sub(r"`", "", s_unmd).strip()
        s_norm = re.sub(r"\s+", " ", s_plain).strip()
        s_low = s_norm.lower()

        # Exact server-originated deterministic process lines (never LLM output, never substrings)
        if ctx.trusted_process_lines and cls._norm_meta_line(s_plain) in ctx.trusted_process_lines:
            return True

        # Primary backing source: '<title>'. (strictly bound to expected_preferred_source)
        pm = re.fullmatch(r"primary\s+backing\s+source:\s*'([^']+)'\.?", s_low)
        if pm:
            return (
                ctx.source_origin == "server_decision"
                and bool(ctx.expected_preferred_source)
                and pm.group(1).strip().lower() == ctx.expected_preferred_source.strip().lower()
            )

        # Source attribution: <title> [§<sec>|(<sec>)] (trust score X.XX) [Source N].
        sam = cls._SOURCE_ATTR_META_RE.fullmatch(s_norm)
        if sam:
            t_low = sam.group(1).strip().lower()
            sec_raw = sam.group(2) if sam.group(2) is not None else sam.group(3)
            sec_val = sec_raw.strip().lower() if sec_raw else None
            score_str = sam.group(4)
            src_idx = int(sam.group(5))
            if not (1 <= src_idx <= num_citations):
                return False
            p = prov_by_index.get(src_idx)
            if p is None:
                return False
            p_sec = p.section.strip().lower() if p.section else None
            p_score = f"{p.trust_score:.2f}" if p.trust_score is not None else None
            return p.source_title.strip().lower() == t_low and p_sec == sec_val and p_score == score_str

        # Deterministic verdict label ONLY (must match authoritative decision outcome)
        vm = cls._VERDICT_LABEL_ONLY_RE.fullmatch(s_norm)
        if vm:
            return (
                ctx.source_origin == "server_decision"
                and bool(ctx.expected_decision)
                and vm.group(1).strip().upper() == ctx.expected_decision.strip().upper()
            )

        # Exact conflict classification enum (must match authoritative conflict type AND severity)
        cm = cls._CONFLICT_CLASS_META_RE.fullmatch(s_norm)
        if cm:
            return (
                ctx.source_origin == "server_contract"
                and has_conflicts
                and bool(ctx.expected_conflict_type)
                and bool(ctx.expected_conflict_severity)
                and cm.group(1).strip().upper() == ctx.expected_conflict_type.strip().upper()
                and cm.group(2).strip().upper() == ctx.expected_conflict_severity.strip().upper()
            )

        # Scope summary line (must match exact authoritative scope_summary.label and workspace_id)
        if s_low.startswith("scope:"):
            if ctx.source_origin != "server_contract" or not ctx.expected_scope_label:
                return False
            actual_label = re.sub(r"\s+", " ", s_norm.split(":", 1)[1]).strip()
            exp_label = re.sub(r"\s+", " ", ctx.expected_scope_label).strip()
            if actual_label.lower() != exp_label.lower():
                return False
            ws_m = re.search(r"\bworkspace:\s*([a-z0-9_-]+)", actual_label, re.IGNORECASE)
            if ws_m:
                return bool(ctx.workspace_id) and ws_m.group(1).lower() == ctx.workspace_id.strip().lower()
            return True

        # Verification status telemetry (ALL 4 fields must match authoritative contract/verifier values)
        vsm = cls._VERIF_STATUS_META_RE.fullmatch(s_norm)
        if vsm:
            return (
                ctx.source_origin == "server_contract"
                and bool(ctx.expected_verification_status)
                and ctx.expected_claim_count is not None
                and ctx.expected_grounding_pct is not None
                and bool(ctx.expected_temporal_validity)
                and vsm.group(1).strip().upper() == ctx.expected_verification_status.strip().upper()
                and int(vsm.group(2)) == ctx.expected_claim_count
                and int(vsm.group(3)) == ctx.expected_grounding_pct
                and vsm.group(4).strip().lower() == ctx.expected_temporal_validity.strip().lower()
            )

        # Governance Audit ID + Risk Assessment (BOTH must match authoritative decision response)
        am = cls._AUDIT_ID_META_RE.fullmatch(s_norm)
        if am:
            return (
                ctx.source_origin == "server_decision"
                and mode == "action_evaluation"
                and bool(ctx.expected_audit_id)
                and bool(ctx.expected_risk_level)
                and am.group(1).strip() == ctx.expected_audit_id.strip()
                and am.group(2).strip().upper() == ctx.expected_risk_level.strip().upper()
            )

        return False

    @classmethod
    def _is_non_assertion_line(cls, line: str) -> bool:
        """Return True ONLY for empty/divider lines and exact standalone non-factual structural labels.

        NEVER exempts factual metadata enums, verdict lines, trust values, or trailing prose.
        """
        s = (line or "").strip()
        if not s or re.fullmatch(r"[-=*_]{3,}", s):
            return True
        s_clean = cls._strip_leading_decor(s)
        if not s_clean:
            return True
        s_plain = re.sub(r"\*\*|\*|`", "", s_clean).strip()
        if s_plain.startswith("(") and s_plain.endswith(")"):
            s_plain_inner = s_plain[1:-1].strip()
        else:
            s_plain_inner = s_plain
        s_norm = re.sub(r"\s+", " ", s_plain_inner).strip('"\u201c\u201d\' :.').lower()
        return s_norm in cls._EXACT_STRUCTURAL_LABELS

    @classmethod
    def _split_compound_clauses(cls, sentence: str) -> list[str]:
        """Split independent compound propositions while preserving per-clause [Source X] attribution.

        Splits on semicolons, contrastive conjunctions (but/however/whereas/while), em-dashes,
        and ordinary coordinating 'and' when followed by an independent subject/clause marker
        (excluding 'between X and Y' comparison phrases). Every clause lacking its own inline
        tag inherits the sentence's citation tag(s) so no unsupported clause escapes verification.
        """
        if not sentence:
            return []
        # First split on semicolons, em-dashes, or contrastive conjunctions.
        # Do NOT split on en-dashes (–), which appear in document titles (e.g. "Workspace – Specific Terms").
        primary = re.split(
            r"(?:;\s+|\s+—\s+|,\s+(?=(?:but|however|whereas|while)\b))",
            sentence,
            flags=re.IGNORECASE,
        )
        # Then split ordinary coordinating 'and' introducing an independent proposition,
        # unless inside a 'between ... and ...' construction.
        indep_and_re = re.compile(
            r"(?:,\s+|\s+)\band\s+(?=(?:employees?|staff|contractors?|executives?|managers?|vendors?|interns?|admins?|administrators?|customers?|clients?|policies?|sources?|rules?|there\s+(?:is|are)|it\s+(?:is|must|may|shall|will)|they\s+(?:are|must|may|shall|will)|source\s+\d+)\b)",
            re.IGNORECASE,
        )
        parts: list[str] = []
        for seg in primary:
            if re.search(r"\bbetween\b", seg, re.IGNORECASE):
                parts.append(seg)
            else:
                parts.extend(indep_and_re.split(seg))
        if len(parts) <= 1:
            return [sentence]
        # Inherit sentence citation tag(s) for clauses that lack their own [Source X] tag.
        all_tags = cls.SOURCE_PATTERN.findall(sentence)
        tag_suffix = " " + " ".join(f"[Source {t}]" for t in dict.fromkeys(all_tags)) if all_tags else ""
        cleaned_parts: list[str] = []
        for p in parts:
            pc = p.strip()
            pc = re.sub(r"^(?:but|however|whereas|while)\s+", "", pc, flags=re.IGNORECASE).strip()
            if not pc:
                continue
            if not cls.SOURCE_PATTERN.search(pc) and tag_suffix:
                pc = pc + tag_suffix
            cleaned_parts.append(pc)
        return cleaned_parts if cleaned_parts else [sentence]

    @classmethod
    def _split_citation_segments(cls, line: str) -> list[str]:
        """Separate citation-bearing clauses from any uncited lowercase/punctuation-led tails.

        Guarantees that once a citation cluster [Source N] closes a statement:
          - Any sentence-ending punctuation (.!?) before OR after [Source N] followed by
            non-empty content splits unconditionally (even lowercase, digits, or punctuation).
          - Any punctuation-led non-connector tail (e.g. '! enabled', ', active.', '- extra',
            '(note)', '`flag`') splits unconditionally without inheriting the citation.
          - Any trailing lowercase text with NO subsequent citation tag in the remainder splits
            unconditionally (e.g. 'Limit is $880 [Source 1] status is active.').
          - Only legitimate mid-sentence inline citations followed by another citation (e.g.
            'between Handbook [Source 1] requiring VPN and SaaS Policy [Source 2] ...') or
            compound connectors handled by _split_compound_clauses() stay together.
        """
        if not line:
            return []
        # Split on sentence-ending punctuation followed by whitespace regardless of next char case/punct
        # (does NOT split decimals like 0.95 or $1,500.50 since no whitespace follows the dot).
        sent_parts = re.split(r"(?<=[.!?])\s+(?!\[(?:Source\s*)?\d+\])(?=\S)", line)
        out: list[str] = []
        cite_cluster_re = re.compile(r"\[(?:Source\s*)?\d+\](?:\s*\[(?:Source\s*)?\d+\])*")
        connector_re = re.compile(r"^,\s*(?:and|but|however|whereas|while)\b", re.IGNORECASE)
        intro_attr_re = re.compile(r"^(?:based\s+on|according\s+to|per|under)\b", re.IGNORECASE)
        for sp in sent_parts:
            cur = sp.strip()
            if not cur:
                continue
            while cur:
                m = cite_cluster_re.search(cur)
                if not m:
                    out.append(cur)
                    break
                end = m.end()
                before = cur[:m.start()].rstrip()
                tail_raw = cur[end:]
                if not tail_raw or not tail_raw.strip():
                    out.append(cur)
                    break
                # Keep trailing closing punctuation with the citation ONLY if nothing follows.
                tail_stripped_lead = tail_raw.lstrip()
                has_later_cite = bool(cite_cluster_re.search(tail_stripped_lead))
                sent_ended_before = bool(before and before[-1] in ".!?")
                starts_with_term_punct = bool(re.match(r"^[.!?;:—]", tail_stripped_lead))
                starts_with_non_conn_punct = bool(
                    tail_stripped_lead
                    and not tail_stripped_lead[0].isalnum()
                    and not connector_re.match(tail_stripped_lead)
                    and not re.fullmatch(r"[.!?,;:)\"'`\]\s]+", tail_stripped_lead)
                )
                is_only_punct = bool(re.fullmatch(r"[.!?,;:)\"'`\]\s]+", tail_stripped_lead))
                if is_only_punct:
                    out.append(cur)
                    break
                # Compound connector (', and ...', ', while ...') is delegated to _split_compound_clauses.
                if connector_re.match(tail_stripped_lead) and not sent_ended_before:
                    out.append(cur)
                    break
                # Introductory attribution phrase ('Based on our policy [Source 1], <claim>.') binds to [Source 1]
                # so the following clause is verified strictly against [Source 1] (cannot smuggle unsupported prose).
                if (
                    not sent_ended_before
                    and intro_attr_re.match(before)
                    and tail_stripped_lead.startswith(",")
                    and not has_later_cite
                ):
                    out.append(cur)
                    break
                if sent_ended_before or starts_with_term_punct or starts_with_non_conn_punct or not has_later_cite:
                    head = cur[:end].strip()
                    # Attach pure closing punct (., !, ?) right after [Source N] to head, not tail.
                    pm = re.match(r"^([.!?]+)\s*(.*)$", tail_raw)
                    if pm:
                        head = head + pm.group(1)
                        tail_next = pm.group(2).strip()
                    else:
                        tail_next = tail_stripped_lead
                    if head:
                        out.append(head)
                    cur = tail_next
                    continue
                # Legitimate mid-sentence citation followed by participial phrase + another citation.
                out.append(cur)
                break
        return out

    @classmethod
    def _split_material_assertions(
        cls,
        text: str,
        *,
        cited_source_titles: Optional[set[str]] = None,
        num_citations: int = 0,
        has_conflicts: bool = False,
        mode: str = "document_qa",
        verification_context: Optional[VerificationContext] = None,
    ) -> list[str]:
        """Decompose candidate text into atomic material segments for explicit disposition.

        Every non-empty line is checked strictly:
          - Empty/divider or exact standalone non-factual structural label -> EXACT_STRUCTURAL (exempt).
          - Exact authoritative metadata line bound to VerificationContext -> TRUSTED_METADATA (exempt).
          - Recognized heading prefix with payload -> strip prefix ONLY; verify payload!
          - Unrecognized heading or arbitrary prose -> ALWAYS emitted for verification.
        """
        titles = cited_source_titles or set()
        assertions: list[str] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or re.fullmatch(r"[-=*_]{3,}", line):
                continue
            if cls._match_exact_metadata_line(
                line,
                cited_source_titles=titles,
                num_citations=num_citations,
                has_conflicts=has_conflicts,
                mode=mode,
                verification_context=verification_context,
            ):
                continue
            if cls._is_non_assertion_line(line):
                continue
            stripped = cls._strip_leading_decor(line)
            if not stripped:
                continue
            line_no_md = re.sub(r"\*\*|\*|`", "", stripped).strip()
            if cls._HEADING_PREFIX_RE.match(line_no_md):
                payload = cls._HEADING_PREFIX_RE.sub("", line_no_md, count=1).strip()
                if not payload:
                    continue
                if cls._match_exact_metadata_line(
                    payload,
                    cited_source_titles=titles,
                    num_citations=num_citations,
                    has_conflicts=has_conflicts,
                    mode=mode,
                    verification_context=verification_context,
                ):
                    continue
                if cls._is_non_assertion_line(payload):
                    continue
                stripped = payload
            for seg in cls._split_citation_segments(stripped):
                seg_c = seg.strip()
                if not seg_c:
                    continue
                if cls._match_exact_metadata_line(
                    seg_c,
                    cited_source_titles=titles,
                    num_citations=num_citations,
                    has_conflicts=has_conflicts,
                    mode=mode,
                    verification_context=verification_context,
                ):
                    continue
                if cls._is_non_assertion_line(seg_c):
                    continue
                assertions.extend(cls._split_compound_clauses(seg_c))
        return assertions

    @classmethod
    def _classify_source_relationship(cls, cited_citations: list[dict[str, Any]]) -> str:
        """Conservative 3-way deterministic relationship classifier for cited passages.

        Returns one of:
          - "COMPATIBLE": demonstrable shared scope/role/bound/currency/amount/polarity.
          - "CONFLICTING": demonstrable disagreement on the SAME role, topic, conditionality,
              temporal scope, and unit/currency (either incompatible numeric values with matching
              bound direction, permission/obligation vs prohibition, or explicit replacement of
              a mandatory obligation).
          - "INDETERMINATE": insufficient evidence to establish either agreement or conflict
              (different roles, different categories, different years/conditions/currencies,
              unrelated text, or different wording without structural contradiction).

        Different normalized text, wording, document names, or lengths NEVER establish conflict.
        """
        if len(cited_citations) < 2:
            return "INDETERMINATE"

        feats = [cls._extract_proposition_features(cls._citation_text(c)) for c in cited_citations]
        saw_compatible = False

        for i in range(len(feats)):
            for j in range(i + 1, len(feats)):
                a, b = feats[i], feats[j]
                norm_a = re.sub(r"[^a-z0-9$€£₹%]+", " ", a["raw"]).strip()
                norm_b = re.sub(r"[^a-z0-9$€£₹%]+", " ", b["raw"]).strip()
                if not norm_a or not norm_b:
                    continue
                if norm_a == norm_b:
                    saw_compatible = True
                    continue

                # Explicit replacement of a mandatory requirement on the same core subject token:
                # REQUIRE affirmative matching scope (exact same roles OR explicit universal scope)
                # AND conditionality/temporal parity. Missing/unrecognized role is UNKNOWN — never universal!
                a_topic = a["topic_stems"]
                b_topic = b["topic_stems"]
                shared = a_topic & b_topic
                scope_rel = cls._compare_role_scopes(a, b)
                if (
                    scope_rel == "MATCHING"
                    and shared
                    and a["has_cond"] == b["has_cond"]
                    and a["has_hist"] == b["has_hist"]
                    and (not a["years"] or not b["years"] or a["years"] == b["years"])
                    and bool(a["years"]) == bool(b["years"])
                    and ((a["has_obl"] and b["replaces_mandatory"]) or (b["has_obl"] and a["replaces_mandatory"]))
                ):
                    return "CONFLICTING"

                # Scope parity checks: mismatched roles, conditionality, or temporal scope => INDETERMINATE.
                if a["roles"] != b["roles"]:
                    continue
                if a["has_cond"] != b["has_cond"]:
                    continue
                if a["has_hist"] != b["has_hist"]:
                    continue
                if a["years"] and b["years"] and a["years"] != b["years"]:
                    continue
                if bool(a["years"]) != bool(b["years"]):
                    continue

                # Topic overlap (excluding role tokens and stopwords) must establish same policy subject.
                if not a_topic or not b_topic:
                    continue
                min_len = min(len(a_topic), len(b_topic))
                overlap = len(shared) / min_len if min_len else 0.0
                a_only = a_topic - b_topic
                b_only = b_topic - a_topic
                bound_a = ("upper" if a["has_upper"] else "lower" if a["has_lower"] else "exact" if a["has_exact"] else "neutral")
                bound_b = ("upper" if b["has_upper"] else "lower" if b["has_lower"] else "exact" if b["has_exact"] else "neutral")

                # 2. Direct polarity / permission-vs-prohibition contradiction on same scope & high overlap.
                if overlap >= 0.60 and (
                    (a["has_prohib"] and (b["has_perm"] or b["has_obl"]) and not b["has_prohib"])
                    or (b["has_prohib"] and (a["has_perm"] or a["has_obl"]) and not a["has_prohib"])
                    or (a["has_neg"] != b["has_neg"] and (not a["amounts"] and not b["amounts"]))
                ):
                    return "CONFLICTING"

                # 3. Same-scope numeric discrepancy vs compatibility.
                if a["amounts"] and b["amounts"]:
                    if len(a["amounts"]) == 1 and len(b["amounts"]) == 1:
                        (ua, va), (ub, vb) = a["amounts"][0], b["amounts"][0]
                        if ua != ub:
                            # Different currencies are NOT automatically conflicting.
                            continue
                        if bound_a != bound_b and not ({bound_a, bound_b} <= {"upper", "neutral"}):
                            continue
                        if va == vb:
                            if a["has_neg"] == b["has_neg"] and overlap >= 0.50:
                                saw_compatible = True
                            continue
                        # Different amounts with same unit, role, conditionality, temporal scope, and bound:
                        # Fail closed (INDETERMINATE) whenever both sides introduce non-generic scope/category
                        # nouns absent from the other (e.g., hotel vs meal, domestic vs international,
                        # flight vs train). Only clearly same-scope propositions qualify as CONFLICTING.
                        generic_policy_stems = frozenset({
                            "limit", "reimburse", "request", "eligible", "permit", "require",
                            "window", "standard", "total", "expense", "maximum", "minimum",
                            "policy", "allowance", "budget",
                        })
                        a_specific_only = a_only - generic_policy_stems
                        b_specific_only = b_only - generic_policy_stems
                        if a_specific_only and b_specific_only:
                            continue
                        if overlap >= 0.67 or (a_only == set() and b_only == set() and len(shared) >= 2):
                            return "CONFLICTING"
                        continue
                    continue

                # 4. Non-numeric compatible paraphrase (same polarity, bound, role, high overlap)
                if a["has_neg"] == b["has_neg"] and bound_a == bound_b and overlap >= 0.70:
                    saw_compatible = True

        return "COMPATIBLE" if saw_compatible else "INDETERMINATE"

    @classmethod
    def _sources_actually_disagree(cls, cited_citations: list[dict[str, Any]]) -> bool:
        """Return True ONLY when cited passages are demonstrably CONFLICTING (never mere text difference)."""
        return cls._classify_source_relationship(cited_citations) == "CONFLICTING"

    @classmethod
    def _check_assertion_against_text(
        cls,
        assertion: str,
        source_text: str,
        *,
        has_conflicts: bool = False,
        cited_count: int = 1,
        cited_citations: Optional[list[dict[str, Any]]] = None,
    ) -> list[str]:
        """Conservative structured proposition checks against specific cited passage text.

        NOTE: Deterministic lexical, modality, bound, temporal, role, and overlap checks
        are NOT general semantic NLI entailment. Unsupported propositions fail closed.
        NO early-success shortcut may bypass mandatory polarity, modality, bound, temporal,
        entity/role, modifier, and conflict-validity checks.
        """
        issues: list[str] = []
        a_norm = re.sub(r"\s+", " ", assertion).strip()
        a_clean = cls.SOURCE_PATTERN.sub("", a_norm)
        a_clean = re.sub(r"\*\*|\*|`", "", a_clean).strip()
        if not re.search(r"[a-zA-Z0-9]", a_clean):
            return issues
        a_low = a_clean.lower()
        s_low = (source_text or "").lower()

        a_body = re.sub(
            r"^(?:supporting operative rule|verification requirement|term in [^:]+|condition|exception|path [ab][^:]*|bottom-line answer|based on the authorized evidence reviewed|additionally|however|furthermore|note):\s*",
            "",
            a_low,
        ).strip()
        # Only skip exact standalone non-factual structural labels (never factual metadata enums or prose).
        if a_low.rstrip(":.") in cls._EXACT_STRUCTURAL_LABELS:
            return issues

        # Check conflict-framing assertions strictly — NEVER return early before validating
        # demonstrable disagreement and checking for smuggled obligations, roles, or modifiers.
        claims_conflict = bool(
            re.search(r"\b(?:conflict|conflicts|dispute|disputed|contradict|contradicts|contradiction|discrepancy|diverg|differ|differs|disagree|disagrees)\b", a_body)
        )
        is_valid_meta_conflict = False
        if claims_conflict:
            if not has_conflicts:
                issues.append(
                    f"Unsupported conflict assertion: answer claims a policy conflict when has_conflicts is False ('{a_clean[:90]}')."
                )
            elif cited_count >= 2:
                cits_for_check = cited_citations or []
                rel = cls._classify_source_relationship(cits_for_check) if cits_for_check else "INDETERMINATE"
                if rel == "COMPATIBLE":
                    issues.append(
                        f"Fabricated conflict: cited sources express compatible propositions, not a conflict ('{a_clean[:90]}')."
                    )
                elif rel != "CONFLICTING":
                    issues.append(
                        f"Indeterminate conflict assertion: cited sources do not demonstrably conflict ('{a_clean[:90]}')."
                    )
                else:
                    # Only pure meta-conflict statements (no smuggled modifiers, novel roles,
                    # unestablished obligations/entitlements, or bound reversals) bypass stem-overlap.
                    is_valid_meta_conflict = True

        # Short verbatim condition/exception qualifiers preserve the owning clause's trigger text.
        is_qualifier_line = bool(re.match(r"^(?:applies provided that|exception applies where:)", a_body))
        if is_qualifier_line:
            qual_clause = re.sub(r"^(?:applies provided that|exception applies where:)\s*", "", a_body).strip(" .")
            if qual_clause and qual_clause in s_low:
                return issues

        # Strip explicit prohibitions before detecting positive permission/obligation cues.
        a_no_prohib = cls._PROHIBITION_RE.sub(" ", a_body)
        s_no_prohib = cls._PROHIBITION_RE.sub(" ", s_low)

        # 1. Negation / Prohibition / Polarity consistency
        a_has_neg = bool(cls._NEGATION_RE.search(a_body))
        s_has_neg = bool(cls._NEGATION_RE.search(s_low))
        a_has_prohib = bool(cls._PROHIBITION_RE.search(a_body))
        s_has_prohib = bool(cls._PROHIBITION_RE.search(s_low))
        if a_has_neg and not s_has_neg:
            issues.append(f"Polarity mismatch: assertion introduces negation/prohibition absent from cited evidence ('{a_clean[:90]}').")
        elif s_has_neg and not a_has_neg and not is_valid_meta_conflict:
            issues.append(f"Polarity mismatch: assertion omits negation/prohibition present in cited evidence ('{a_clean[:90]}').")

        # 2. Deontic modality & entitlement consistency (including neutral/bounded evidence!)
        a_has_obl = bool(cls._OBLIGATION_RE.search(a_no_prohib))
        s_has_obl = bool(cls._OBLIGATION_RE.search(s_no_prohib))
        a_has_perm = bool(cls._PERMISSION_RE.search(a_no_prohib))
        s_has_perm = bool(cls._PERMISSION_RE.search(s_no_prohib))
        if a_has_obl and not s_has_obl:
            issues.append(
                f"Modality/entitlement mismatch: assertion asserts obligation/entitlement not established by cited evidence ('{a_clean[:90]}')."
            )
        elif a_has_perm and s_has_prohib and not is_valid_meta_conflict:
            issues.append(
                f"Prohibition reversal: assertion permits an action prohibited by cited evidence ('{a_clean[:90]}')."
            )
        elif a_has_perm and s_has_obl and not s_has_perm and not is_valid_meta_conflict:
            issues.append(
                f"Modality mismatch: assertion weakens obligation ('must'/'required') to permission ('may'/'optional') ('{a_clean[:90]}')."
            )
        elif a_has_prohib and not s_has_prohib and not s_has_neg:
            issues.append(
                f"Prohibition mismatch: assertion prohibits an action not prohibited by cited evidence ('{a_clean[:90]}')."
            )

        # 3. Quantitative bound / direction consistency (maximum vs minimum vs exact/fixed)
        a_upper = bool(cls._BOUND_UPPER_RE.search(a_body))
        s_upper = bool(cls._BOUND_UPPER_RE.search(s_low))
        a_lower = bool(cls._BOUND_LOWER_RE.search(a_body))
        s_lower = bool(cls._BOUND_LOWER_RE.search(s_low))
        a_exact = bool(cls._BOUND_EXACT_RE.search(a_body))
        s_exact = bool(cls._BOUND_EXACT_RE.search(s_low))
        if a_lower and s_upper and not s_lower:
            issues.append(
                f"Quantitative bound reversal: assertion states a minimum/lower bound against upper-bound evidence ('{a_clean[:90]}')."
            )
        elif a_upper and s_lower and not s_upper:
            issues.append(
                f"Quantitative bound reversal: assertion states a maximum/upper bound against lower-bound evidence ('{a_clean[:90]}')."
            )
        elif a_exact and (s_upper or s_lower) and not s_exact:
            issues.append(
                f"Quantitative bound mismatch: assertion converts a limit/threshold into a fixed or guaranteed entitlement ('{a_clean[:90]}')."
            )

        # 4. Condition / Exception consistency
        s_has_cond = bool(cls._CONDITION_RE.search(s_low))
        a_has_cond = bool(cls._CONDITION_RE.search(a_body))
        if s_has_cond and not a_has_cond and len(a_body.split()) >= 5 and not is_valid_meta_conflict:
            if a_body.rstrip(".") not in s_low:
                issues.append(f"Condition/exception omission: cited evidence contains conditional qualifier absent from assertion ('{a_clean[:90]}').")
        elif a_has_cond and not s_has_cond:
            issues.append(f"Condition/exception mismatch: assertion introduces conditional qualifier absent from cited evidence ('{a_clean[:90]}').")

        # 5. Temporal applicability consistency (historical/past evidence vs current/present assertion)
        s_has_hist = bool(cls._HISTORICAL_RE.search(s_low))
        a_has_hist = bool(cls._HISTORICAL_RE.search(a_body))
        a_has_curr = bool(cls._CURRENT_RE.search(a_body))
        s_years = set(cls._YEAR_MARKER_RE.findall(s_low))
        a_years = set(cls._YEAR_MARKER_RE.findall(a_body))
        if s_has_hist and a_has_curr and not a_has_hist and not is_valid_meta_conflict:
            issues.append(
                f"Temporal applicability mismatch: historical/past evidence presented as current fact ('{a_clean[:90]}')."
            )
        elif s_years and re.search(r"\b(?:current|currently|now|presently|today|effective now)\b", a_body) and not (s_years & a_years):
            issues.append(
                f"Temporal applicability mismatch: year-scoped evidence ({sorted(s_years)}) generalized as current ('{a_clean[:90]}')."
            )

        # 6. Actor / Role / Entity identity check
        a_groups = cls._extract_role_groups(a_body)
        s_groups = cls._extract_role_groups(s_low)
        novel_groups = a_groups - s_groups
        if novel_groups:
            if s_groups or (novel_groups & cls._PRIVILEGED_OR_DISTINCT_GROUPS):
                issues.append(
                    f"Entity/actor mismatch: assertion references role group(s) {sorted(novel_groups)} absent from cited evidence {sorted(s_groups)} ('{a_clean[:90]}')."
                )

        # 7. Unsupported strong modifier check (e.g., advance/cash/automatic/unlimited)
        a_words = set(re.findall(r"[a-z]+", a_body))
        s_words = set(re.findall(r"[a-z]+", s_low))
        unsupported_mods = (a_words & cls._UNSUPPORTED_MODIFIERS) - s_words
        if unsupported_mods:
            issues.append(
                f"Unsupported modifier(s) {sorted(unsupported_mods)} absent from cited evidence ('{a_clean[:90]}')."
            )

        # 8. Substantive canonical stem overlap (rejects wrong event / weak lexical overlap,
        # including short 1-stem assertions such as "Active. [Source 1]").
        # Pure meta-conflict summary sentences (already checked for genuine disagreement and zero
        # smuggled roles/modifiers/obligations/bounds above) may include conflict-framing nouns.
        if not is_valid_meta_conflict:
            a_stems = cls._stem_tokens(a_body)
            s_stems = cls._stem_tokens(s_low)
            if len(a_stems) >= 1 and s_stems:
                shared = a_stems & s_stems
                overlap_ratio = len(shared) / len(a_stems)
                if len(shared) == 0 or overlap_ratio < 0.50:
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
        verification_context: Optional[VerificationContext] = None,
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
        if num_citations == 0:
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

        # 2b. Require inline citation markers when citations exist in ALL factual verification modes
        if num_citations > 0 and not valid_indices:
            warnings.append(
                "Answer contains statements without inline citation markers [Source X]."
            )

        # 3. Validate numerical/entity assertions strictly against the CITED passages
        # (never against unrelated uncited retrieved evidence).
        cited_evidence_corpus = [cls._citation_text(citations[idx - 1]) for idx in valid_indices]
        cited_text_block = " ".join(cited_evidence_corpus).lower()
        cited_source_titles = {
            str(c.get("source_title") or "").strip().lower()
            for c in citations
            if c.get("source_title")
        }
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
            if not cls._entity_supported_in_text(entity, cited_text_block):
                unverified_numbers.append(entity)

        if unverified_numbers:
            warnings.append(
                f"Found unverified numerical/quantity assertions not present in evidence: {', '.join(unverified_numbers)}"
            )

        # 4b. Common mandatory proposition verification across ALL factual modes.
        # Fail-closed segment disposition contract:
        #   A. SUPPORTED_FACTUAL: valid inline citation(s) passing all proposition checks,
        #      OR exact verbatim substring of cited evidence.
        #   B. EXACT_STRUCTURAL: standalone non-factual formatting/label (already excluded).
        #   C. TRUSTED_METADATA: exact verified server metadata line with zero trailing prose.
        #   D. UNSUPPORTED_OR_INDETERMINATE: default for ALL other alphanumeric content.
        # No keyword blacklist or stem-count threshold may exempt arbitrary uncited prose.
        # NOTE: Deterministic checks are NOT general semantic NLI entailment.
        semantic_issues: list[str] = []
        if num_citations > 0:
            for assertion in cls._split_material_assertions(
                entity_check_text,
                cited_source_titles=cited_source_titles,
                num_citations=num_citations,
                has_conflicts=has_conflicts,
                mode=mode,
                verification_context=verification_context,
            ):
                a_src_nums = sorted({int(m) for m in cls.SOURCE_PATTERN.findall(assertion) if m.isdigit()})
                a_valid_nums = [n for n in a_src_nums if 1 <= n <= num_citations]
                if a_valid_nums:
                    selected_cits = [citations[n - 1] for n in a_valid_nums]
                    per_claim_corpus = " ".join(cls._citation_text(c) for c in selected_cits).lower()
                    # Check numeric/currency/date entities strictly against THIS assertion's own cited source(s)
                    for ent in cls.NUMERIC_ENTITY_PATTERN.findall(assertion):
                        if not cls._entity_supported_in_text(ent, per_claim_corpus):
                            if ent not in unverified_numbers:
                                unverified_numbers.append(ent)
                            semantic_issues.append(
                                f"Citation association mismatch: '{ent}' is not supported by its cited source(s) {a_valid_nums}."
                            )
                    semantic_issues.extend(
                        cls._check_assertion_against_text(
                            assertion,
                            per_claim_corpus,
                            has_conflicts=has_conflicts,
                            cited_count=len(a_valid_nums),
                            cited_citations=selected_cits,
                        )
                    )
                else:
                    # Uncited segment in ANY mode: fail closed by default!
                    # Permit ONLY exact verbatim substrings of cited passages (A),
                    # exact standalone non-factual labels (B), or exact verified metadata (C).
                    a_stripped = re.sub(r"^(?:\*\*Condition:\*\*|\*\*Exception:\*\*)\s*", "", assertion).strip()
                    a_unmd = re.sub(r"\*\*|\*|`", "", a_stripped).lower().strip()
                    a_low = a_unmd.strip('"\u201c\u201d\'. ')
                    if not re.search(r"[a-z0-9]", a_low):
                        continue
                    is_verbatim_from_cited = bool(a_low) and (a_low in cited_text_block)
                    is_exact_structural = a_low.rstrip(":.") in cls._EXACT_STRUCTURAL_LABELS
                    is_verified_metadata = cls._match_exact_metadata_line(
                        a_stripped,
                        cited_source_titles=cited_source_titles,
                        num_citations=num_citations,
                        has_conflicts=has_conflicts,
                        mode=mode,
                        verification_context=verification_context,
                    )
                    if not is_verbatim_from_cited and not is_exact_structural and not is_verified_metadata:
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
        if num_citations > 0 and not valid_indices:
            score -= 0.30
        if unverified_numbers:
            score -= 0.25 * min(len(unverified_numbers), 3)
        if semantic_issues:
            score -= 0.25 * min(len(semantic_issues), 3)
        if has_conflicts and not disputed_conflict_flagged:
            score -= 0.25
        score = max(0.0, min(1.0, score))

        # 7. Determine Final Verification Status (STRICT FAIL-CLOSED ACROSS ALL MODES)
        # Only fully supported answers with zero unverified numbers, zero semantic
        # mismatches, zero invalid citations, and valid inline markers may return is_verified=True.
        if invalid_indices:
            status = "CITATION_MISMATCH"
            is_verified = False
        elif unverified_numbers or semantic_issues:
            status = "PARTIALLY_GROUNDED"
            is_verified = False
        elif not valid_indices and num_citations > 0:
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
