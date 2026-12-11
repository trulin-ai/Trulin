"""
Input Understanding & Intent Recovery Service.

Classifies raw user input before retrieval or abstention into:
- clean_question
- policy_fragment
- follow_up
- action_proposal
- greeting

For fragments and incomplete excerpts, detects likely policy topics using
configurable concept groups and constructs a normalized retrieval query
without inventing or asserting any policy conclusion.
"""

from dataclasses import dataclass, field
import re
from typing import Any, Dict, List, Optional, Sequence


CONCEPT_GROUP_REGISTRY: Dict[str, Dict[str, Any]] = {
    "supplier_assessment": {
        "display_name": "Supplier assessment",
        "minimum_groups": 2,
        "groups": [
            ["supplier", "suppliers", "vendor", "vendors", "third party", "third-party"],
            ["self-assessment", "self assessment", "questionnaire", "assessment", "assessments"],
            ["qualified third party", "qualified", "independent assessor", "assessment provider", "auditor"],
            ["improvement action", "improvement actions", "remediation", "corrective action", "corrective actions"],
        ],
        "clarification_question": (
            "It looks like you may be asking about supplier self-assessment questionnaires, "
            "third-party assessments, or improvement actions. What would you like to know?"
        ),
        "suggested_questions": [
            "Are suppliers required to complete a self-assessment questionnaire?",
            "Who conducts the supplier assessment?",
            "What happens after improvement actions are identified?",
            "Are there deadlines, thresholds, or approval requirements for supplier assessments?",
        ],
    },
    "remote_access_vpn": {
        "display_name": "Remote access & VPN security",
        "minimum_groups": 2,
        "groups": [
            ["vpn", "virtual private network", "tunnel", "secure remote access"],
            ["wifi", "wi-fi", "public wi-fi", "untrusted network", "public network", "hotspot"],
            ["remote", "remote work", "telework", "off-site"],
        ],
        "clarification_question": (
            "It looks like you may be asking about remote access, public Wi-Fi, or VPN requirements. "
            "What specifically would you like to know?"
        ),
        "suggested_questions": [
            "Can remote employees work from public Wi-Fi without a VPN?",
            "When is a corporate VPN required for remote access?",
            "Are there exceptions for using untrusted networks?",
        ],
    },
    "firewall_change": {
        "display_name": "Firewall & production ingress control",
        "minimum_groups": 2,
        "groups": [
            ["firewall", "ingress", "egress", "port", "network security"],
            ["production", "prod", "production environment"],
            ["approve", "approval", "approver", "authorized", "exception", "exceptions"],
        ],
        "clarification_question": (
            "It looks like you may be asking about production firewall or ingress exceptions. "
            "What would you like to clarify?"
        ),
        "suggested_questions": [
            "Who is authorized to approve production ingress firewall exceptions?",
            "What conditions are required for a firewall exception?",
        ],
    },
    "refund_returns": {
        "display_name": "Refunds & returns",
        "minimum_groups": 2,
        "groups": [
            ["refund", "refunds", "return", "returns", "reimbursement"],
            ["digital", "software", "hardware", "subscription", "purchase", "purchases"],
            ["window", "days", "timeframe", "eligible", "eligibility", "proof of purchase"],
        ],
        "clarification_question": (
            "It looks like you may be asking about refund or return eligibility. "
            "What specific rule would you like to check?"
        ),
        "suggested_questions": [
            "What is the return window for digital or hardware purchases?",
            "What conditions apply to a refund request?",
        ],
    },
    "vulnerability_management": {
        "display_name": "Vulnerability management",
        "minimum_groups": 2,
        "groups": [
            ["vulnerability", "vulnerabilities", "vulnerability scanning", "penetration testing", "vulnerability reward"],
            ["remediate", "remediation", "patch", "detect", "identify"],
        ],
        "clarification_question": (
            "It looks like you are asking about vulnerability detection or remediation. "
            "What specific security requirement would you like to check?"
        ),
        "suggested_questions": [
            "How does Google detect and remediate software vulnerabilities across its infrastructure?",
            "What penetration testing or vulnerability scanning controls apply?",
        ],
    },
    "governing_law_and_venue": {
        "display_name": "Governing law & venue",
        "minimum_groups": 1,
        "groups": [
            ["governing law", "applicable law", "governed by", "laws of"],
            ["venue", "jurisdiction", "exclusive jurisdiction", "courts", "court", "santa clara"],
            ["dispute resolution", "arbitration", "litigated", "disputes"],
        ],
        "clarification_question": (
            "It looks like you are asking about governing law, venue, jurisdiction, or dispute resolution. "
            "Which product or agreement's dispute-resolution provision would you like to check?"
        ),
        "suggested_questions": [
            "What governing law and venue apply to Google Maps Platform claims?",
            "Which courts have exclusive jurisdiction over disputes under this agreement?",
        ],
    },
}


@dataclass
class InputAnalysisResult:
    input_type: str  # "clean_question" | "policy_fragment" | "follow_up" | "action_proposal" | "greeting"
    detected_topics: List[str] = field(default_factory=list)
    matched_concept_groups: Dict[str, List[str]] = field(default_factory=dict)
    likely_intent: str = "policy_lookup"
    clarification_needed: bool = False
    clarification_question: Optional[str] = None
    suggested_questions: List[str] = field(default_factory=list)
    retrieval_query: str = ""
    topic_display_name: Optional[str] = None


class InputUnderstandingService:
    """Deterministic input classification, topic/concept-group recovery, and query normalization."""

    _GREETING_RE = re.compile(
        r"^(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|greetings|thanks|thank\s+you)[!.\s]*$",
        re.IGNORECASE,
    )

    _QUESTION_START_RE = re.compile(
        r"^(?:who|what|when|where|why|how|which|am|can|could|may|might|must|shall|should|will|would|do|does|did|is|are|explain|describe|summarize|clarify|interpret)\b",
        re.IGNORECASE,
    )

    _ACTION_PROPOSAL_RE = re.compile(
        r"^(?:can\s+(?:i|we|an?\s+agent|support)|may\s+(?:i|we)|should\s+(?:i|we)|i\s+want\s+to|we\s+need\s+to)\b",
        re.IGNORECASE,
    )

    _FOLLOW_UP_RE = re.compile(
        r"^(?:what\s+about|and\s+(?:what|how|who)|how\s+about|what\s+if|same\s+for|except\s+for)\b",
        re.IGNORECASE,
    )

    @classmethod
    def match_concept_groups(cls, text: str) -> Dict[str, Dict[str, Any]]:
        """Matches input text against configured concept-group domains."""
        normalized = re.sub(r"\bwi[- ]?fi\b", "wifi", (text or "").lower())
        normalized = re.sub(r"[\[\]{}()]", " ", normalized)
        matches: Dict[str, Dict[str, Any]] = {}

        for topic_key, cfg in CONCEPT_GROUP_REGISTRY.items():
            matched_terms: List[str] = []
            groups_hit = 0
            for group in cfg.get("groups", []):
                hit_in_group = None
                for term in group:
                    if re.search(rf"\b{re.escape(term.lower())}\b", normalized):
                        hit_in_group = term
                        break
                if hit_in_group:
                    groups_hit += 1
                    matched_terms.append(hit_in_group)
            if groups_hit >= int(cfg.get("minimum_groups", 2)):
                matches[topic_key] = {
                    "display_name": cfg["display_name"],
                    "groups_hit": groups_hit,
                    "matched_terms": matched_terms,
                }
        return matches

    @classmethod
    def normalize_retrieval_query(cls, raw_text: str) -> str:
        """Cleans bracketed placeholders, stray section numbers, and whitespace for retrieval."""
        cleaned = re.sub(r"[\[\]{}]", " ", raw_text or "")
        # Strip isolated 3+ digit section/list artifacts like "555", but preserve product numbers like "Microsoft 365"
        cleaned = re.sub(r"(?<!Microsoft\s)(?<!Windows\s)(?<!Office\s)(?<!ISO\s)(?<!\S)\d{3,4}(?!\S)", " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:-")
        return cleaned or (raw_text or "").strip()

    @classmethod
    def analyze(
        cls,
        raw_text: str,
        history: Optional[Sequence[dict[str, Any]]] = None,
    ) -> InputAnalysisResult:
        """Classifies raw user input and recovers topics, normalized query, and clarification needs."""
        text = re.sub(r'^["\'“”‘’\s]+|["\'“”‘’,\s]+$', "", raw_text or "").strip()
        if not text:
            text = (raw_text or "").strip()
        retrieval_query = cls.normalize_retrieval_query(text)
        concept_matches = cls.match_concept_groups(text)
        detected_topics = list(concept_matches.keys())
        matched_group_terms = {k: v["matched_terms"] for k, v in concept_matches.items()}

        primary_topic = detected_topics[0] if detected_topics else None
        primary_cfg = CONCEPT_GROUP_REGISTRY.get(primary_topic) if primary_topic else None
        topic_display = primary_cfg["display_name"] if primary_cfg else None

        # 1. Greeting
        if cls._GREETING_RE.match(text):
            return InputAnalysisResult(
                input_type="greeting",
                detected_topics=[],
                likely_intent="greeting",
                clarification_needed=True,
                clarification_question="How can I help you check your organization's verified policies today?",
                suggested_questions=[
                    "Who is authorized to approve production ingress firewall exceptions?",
                    "Can remote employees work from public Wi-Fi without VPN?",
                ],
                retrieval_query=retrieval_query,
            )

        # 2. Follow-up (short referential input with history)
        if history and len(text.split()) <= 10 and cls._FOLLOW_UP_RE.match(text):
            return InputAnalysisResult(
                input_type="follow_up",
                detected_topics=detected_topics,
                matched_concept_groups=matched_group_terms,
                likely_intent="policy_lookup",
                clarification_needed=False,
                retrieval_query=retrieval_query,
                topic_display_name=topic_display,
            )

        # 3. Clean question vs fragment
        has_question_mark = text.endswith("?")
        starts_with_interrogative = bool(cls._QUESTION_START_RE.match(text))
        has_bracket_artifact = bool(re.search(r"\[[^\]]+\]", text))
        is_clean_question = (has_question_mark or starts_with_interrogative) and not has_bracket_artifact

        if is_clean_question:
            if cls._ACTION_PROPOSAL_RE.match(text):
                input_type = "action_proposal"
                likely_intent = "action_assessment"
            else:
                input_type = "clean_question"
                likely_intent = "policy_lookup"
            return InputAnalysisResult(
                input_type=input_type,
                detected_topics=detected_topics,
                matched_concept_groups=matched_group_terms,
                likely_intent=likely_intent,
                clarification_needed=False,
                retrieval_query=retrieval_query,
                topic_display_name=topic_display,
            )

        # 4. Policy fragment / excerpt (no explicit question form, or pasted excerpt with artifacts)
        if primary_cfg:
            clarification_q = primary_cfg["clarification_question"]
            suggestions = list(primary_cfg["suggested_questions"])
        else:
            clarification_q = (
                "It looks like you pasted a policy excerpt or topic fragment rather than a specific question. "
                "What would you like to know from authorized policies?"
            )
            suggestions = [
                f"What are the governing requirements for {retrieval_query[:60]}?" if retrieval_query else "What policy rule applies here?",
                "Who is responsible or authorized to approve this?",
                "What conditions or exceptions apply?",
            ]

        return InputAnalysisResult(
            input_type="policy_fragment",
            detected_topics=detected_topics,
            matched_concept_groups=matched_group_terms,
            likely_intent="policy_lookup",
            clarification_needed=True,
            clarification_question=clarification_q,
            suggested_questions=suggestions,
            retrieval_query=retrieval_query,
            topic_display_name=topic_display,
        )
