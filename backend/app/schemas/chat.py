"""
Chat & Policy Answer Schemas for Context Trust Layer.

Defines the typed answer contract for the Policy Answer Assistant:
1. Structured verified claims with full provenance (subject, predicate, object, modality).
2. Clean separation of verified rules from non-normative section context.
3. Preserved conditions and exceptions extracted from operative evidence.
4. Tri-state conflict classification:
   - CONTEXT_DEPENDENT
   - DIRECT_CONTRADICTION
   - NEEDS_SOURCE_CLARIFICATION
5. Grounding scores, verification status, and scoped document telemetry.
6. Schema Version 2 additions:
   - Response planning metadata (question_type, display_depth, group_by).
   - Structured explanation blocks with statement-level claim mapping.
   - Explicit scope summaries, limitations, and unanswered parts.
"""

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from app.schemas.context import SectionContextItem


class ConflictClassificationType(str, Enum):
    CONTEXT_DEPENDENT = "CONTEXT_DEPENDENT"
    DIRECT_CONTRADICTION = "DIRECT_CONTRADICTION"
    NEEDS_SOURCE_CLARIFICATION = "NEEDS_SOURCE_CLARIFICATION"


class QuestionType(str, Enum):
    LOOKUP = "lookup"                     # Fact, deadline, threshold, single metric
    INTERPRETATION = "interpretation"     # Meaning, scope of restriction, application
    COMPARISON = "comparison"             # Comparison across rules, documents, or terms
    PROCEDURE = "procedure"               # Prerequisites, ordered or unordered steps
    APPROVAL_AUTHORITY = "approval_authority" # Who has authority/role to approve an action
    ACTION_ASSESSMENT = "action_assessment" # Permission to execute an action (ALLOW/BLOCK)
    CONFLICT = "conflict"                 # Disputed pathways / contradictory sources
    OVERVIEW = "overview"                 # Broad policy review / thematic summary
    UNSUPPORTED = "unsupported"           # Abstention / no verified rule in scope


class DisplayDepth(str, Enum):
    BRIEF = "brief"         # 50–100 words
    STANDARD = "standard"   # 120–250 words
    DETAILED = "detailed"   # 300–600 words
    AUTO = "auto"


class ExplanationStatement(BaseModel):
    id: str                               # e.g., "stmt-1"
    text: str                             # The substantive statement
    claim_ids: List[str] = Field(default_factory=list)
    source_indices: List[int] = Field(default_factory=list)
    is_normative: bool = True             # True = operative rule; False = non-normative context
    modality: str = "MUST"                # MUST, MAY, PROHIBITED, OPTIONAL


class ExplanationBlock(BaseModel):
    id: str                               # e.g., "block-1"
    heading: Optional[str] = None         # "Pre-Approval Prerequisites", "Return Criteria"
    block_type: str = "paragraph"         # "paragraph", "checklist", "table", "key_value"
    statements: List[ExplanationStatement] = Field(default_factory=list)


class ResponsePlan(BaseModel):
    question_type: QuestionType = QuestionType.INTERPRETATION
    requested_depth: DisplayDepth = DisplayDepth.AUTO
    resolved_depth: DisplayDepth = DisplayDepth.STANDARD
    scope_status: str = "resolved"        # "resolved", "ambiguous", "unbounded_workspace"
    group_by: str = "topic"               # "topic", "step", "criterion", "entity", "pathway"
    required_sections: List[str] = Field(
        default_factory=lambda: ["summary", "explanation", "conditions", "evidence"]
    )
    unanswered_parts: List[str] = Field(default_factory=list)


class ScopeSummary(BaseModel):
    label: str                            # e.g., "Selected Procurement Policy · v2.4 (Active)"
    document_ids: List[str] = Field(default_factory=list)
    document_titles: List[str] = Field(default_factory=list)
    resolution_status: str = "resolved"   # "resolved", "ambiguous", "unbounded_workspace"
    governance_boundary: Optional[str] = None


class GroundedClaimItem(BaseModel):
    claim_id: str
    source_index: int
    subject: Optional[str] = None
    predicate: Optional[str] = None
    object: Optional[str] = None
    modality: str = "UNSPECIFIED"
    synthesis_eligible: bool = True
    verbatim_evidence: str
    document_title: str
    document_id: Optional[str] = None
    section: Optional[str] = None
    page: int = 1
    trust_score: float = 1.0
    certification_tier: str = "AUTOMATED_CERTIFIED"


class ConflictPathway(BaseModel):
    path_label: str  # e.g., "Path A: Subscription Cancellation"
    source_title: str
    section: Optional[str] = None
    rule_summary: str
    conditions: List[str] = Field(default_factory=list)
    verbatim_quote: str


class ConflictPathwayAnalysis(BaseModel):
    is_conflicted: bool = True
    conflict_type: str = ConflictClassificationType.CONTEXT_DEPENDENT.value
    severity: str = "HIGH"
    conflict_summary: str
    pathways: List[ConflictPathway] = Field(default_factory=list)
    affected_claim_ids: List[str] = Field(default_factory=list)
    recommended_action: str


class AnswerScope(BaseModel):
    document_ids: List[str] = Field(default_factory=list)
    workspace: str = "policy"
    temporal_validity: str = "current"


class RelevanceDecision(BaseModel):
    topical_match: bool = True
    subject_domain: Optional[str] = None
    query_intent: str = "lookup"
    qa_alignment: str = "aligned"  # "aligned", "partial", "unrelated"
    abstention_reason: Optional[str] = None
    retrieved_candidates: int = 0
    relevant_candidates: int = 0
    embedding_source: str = "provider_embedding"
    retrieval_degraded: bool = False
    domain_entity_overlap: List[str] = Field(default_factory=list)


class StructuredClaimV2(BaseModel):
    actor: Optional[str] = None
    action: Optional[str] = None
    condition: Optional[str] = None
    requirement: Optional[str] = None
    modality: str = "UNSPECIFIED"
    scope: Optional[str] = None
    exceptions: List[str] = Field(default_factory=list)
    negation: bool = False
    source_span: Optional[str] = None


class ClaimConditionItem(BaseModel):
    text: str
    claim_id: str
    source_index: int


class DecisionOutcome(str, Enum):
    PERMITTED = "PERMITTED"
    PROHIBITED = "PROHIBITED"
    CONDITIONAL = "CONDITIONAL"
    NOT_ESTABLISHED = "NOT_ESTABLISHED"
    DISPUTED = "DISPUTED"


class EvidenceReaderResult(BaseModel):
    decision: DecisionOutcome = DecisionOutcome.NOT_ESTABLISHED
    selected_claim_ids: List[str] = Field(default_factory=list)
    evidence_roles: Dict[str, str] = Field(default_factory=dict)
    conditions: List[str] = Field(default_factory=list)
    exceptions: List[str] = Field(default_factory=list)
    missing_evidence: List[str] = Field(default_factory=list)
    rationale: str = ""
    validated: bool = True
    validation_errors: List[str] = Field(default_factory=list)


class PolicyAnswerContract(BaseModel):
    # Schema Versioning (Defaults to "2" while preserving all v1 fields)
    schema_version: str = "2"
    status: str = "ANSWERED"  # "ANSWERED", "PARTIAL", "DISPUTED", "ABSTAINED", "CLARIFICATION_NEEDED"

    # Core V1 Fields (Fully Preserved for 100% Backward Compatibility)
    decision_outcome: Optional[str] = None  # PERMITTED, PROHIBITED, CONDITIONAL, NOT_ESTABLISHED, DISPUTED
    bottom_line_answer: str
    conditions: List[str] = Field(default_factory=list)
    conditions_by_claim: List[ClaimConditionItem] = Field(default_factory=list)
    exceptions: List[str] = Field(default_factory=list)
    verified_claims_used: List[GroundedClaimItem] = Field(default_factory=list)
    section_context: List[SectionContextItem] = Field(default_factory=list)
    conflict_analysis: Optional[ConflictPathwayAnalysis] = None
    relevance: Optional[RelevanceDecision] = None
    grounding_score: float = 1.0
    verification_status: str = "VERIFIED"  # "VERIFIED", "PARTIALLY_GROUNDED", "DISPUTED", "NO_VERIFIED_RULE", "CLARIFICATION_NEEDED"
    recommended_human_action: Optional[str] = None
    answer_scope: AnswerScope = Field(default_factory=AnswerScope)

    # Intent Recovery & Clarification Fields
    input_type: Optional[str] = None
    detected_topics: List[str] = Field(default_factory=list)
    clarification_question: Optional[str] = None
    suggested_questions: List[str] = Field(default_factory=list)

    # Adaptive V2 Extensions (Optional / Additive)
    response_plan: Optional[ResponsePlan] = None
    scope_summary: Optional[ScopeSummary] = None
    explanation_blocks: List[ExplanationBlock] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    unanswered_parts: List[str] = Field(default_factory=list)
    wording_metadata: Optional[Dict[str, Any]] = None

    # Conversational Copilot UX Fields (Additive)
    direct_answer: Optional[str] = None
    explanation: Optional[str] = None
    consequences: List[str] = Field(default_factory=list)
    confidence: Optional[float] = None
    answer_status: Optional[str] = None
    suggested_follow_ups: List[str] = Field(default_factory=list)
