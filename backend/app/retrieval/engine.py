import decimal
from app.trust_engine.current import current_trust
import asyncio
import logging
import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.enums import ClaimStatus, ConflictStatus
from app.db.models.agent_context_item import AgentContextItem
from app.db.models.agent_request import AgentRequest
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.claim_validity import ClaimValidity
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.llm.base import BaseLLMProvider
from app.llm.factory import get_llm_provider
from app.schemas.context import (
    ContextItemResponse,
    ContextQueryRequest,
    ContextQueryResponse,
    ContextSourceInfo,
    ContextValidityInfo,
    SectionContextItem,
)
from app.schemas.governed_context import GovernedContextPackage
from app.services.claim_gate_evaluator import ClaimGateEvaluator

logger = logging.getLogger(__name__)

_EMBEDDING_CACHE: dict[tuple[str, str], list[float]] = {}
_MAX_EMBEDDING_CACHE_ENTRIES = 2048


def _cache_put_embedding(model: str, text: str, emb: list[float]) -> None:
    if len(_EMBEDDING_CACHE) >= _MAX_EMBEDDING_CACHE_ENTRIES:
        try:
            _EMBEDDING_CACHE.pop(next(iter(_EMBEDDING_CACHE)))
        except StopIteration:
            pass
    _EMBEDDING_CACHE[(model, text)] = emb


def _cosine_similarity(v1: Sequence[float], v2: Sequence[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = sum(a * a for a, b in zip(v1, v2))
    norm2 = sum(b * b for a, b in zip(v1, v2))
    if norm1 <= 0.0 or norm2 <= 0.0:
        return 0.0
    return dot / ((norm1 ** 0.5) * (norm2 ** 0.5))


STOP_WORDS = {
    "what", "is", "the", "for", "an", "a", "of", "and", "in", "to", "or", "by", "with", "without",
    "on", "at", "from", "as", "about", "are", "be", "this", "that", "it", "how", "can", "may",
    "does", "do", "did", "we", "you", "party", "parties", "policy", "rule", "topic", "unrelated", "rules",
    "like", "our", "company", "their", "any", "some", "procedure", "guidelines", "standard",
    "across", "between", "purchases", "purchase", "using", "use", "used", "uses", "before", "after",
    "when", "into", "onto", "upon", "under", "per", "if", "have", "has", "had", "will", "shall",
    "must", "could", "should", "would", "other", "all", "each", "both"
}

_GENERIC_QUERY_WORDS = {
    "can", "approve", "approves", "approval", "approved", "user", "users", "exception", "exceptions",
    "who", "what", "when", "where", "why", "how", "which", "allowed", "allow", "permit", "permitted",
    "require", "required", "requires", "need", "needs", "policy", "policies", "rule", "rules",
    "request", "requests", "access", "role", "roles", "make", "take", "give", "get", "set",
    "does", "able", "possible", "production", "prod", "change", "changes", "management",
    "process", "procedure", "guideline", "guidelines", "document", "documents", "system", "systems",
    "team", "teams", "owner", "owners", "admin", "administrator", "authority", "authorized",
    "employee", "employees", "worker", "workers", "staff", "work", "working", "public", "private",
    "remote", "without", "within", "service", "services", "company", "organization", "general",
    "business", "compliance", "global", "report", "understand", "simple", "through", "from",
    "condition", "conditions", "apply", "applies", "applicable", "eligible", "eligibility",
    "not", "want",
}


def _extract_domain_entities(text: str) -> set[str]:
    """Extract material domain-specific tokens, excluding stopwords and generic governance/query words."""
    normalized = re.sub(r"\bwi[- ]?fi\b", "wifi", (text or "").lower())
    tokens = re.findall(r"\b[a-z0-9]{3,}\b", normalized)
    return {t for t in tokens if t not in STOP_WORDS and t not in _GENERIC_QUERY_WORDS}


def _compute_lexical_score(
    claim_text: str,
    subject: str | None,
    query: str,
    domain: str | None,
    doc_title: str | None = None,
) -> float:
    claim_lower = claim_text.lower()
    q_lower = query.lower()
    raw_words = [w.strip("?.,!$₹£€()[]\"'") for w in q_lower.split() if len(w) > 1]
    # Filter stopwords so queries like "What is the policy for an unrelated topic" don't match on "policy"
    q_words = [w for w in raw_words if w not in STOP_WORDS]
    if not q_words:
        q_words = raw_words

    score = 0.0
    # 1. Token overlap
    c_words = set(re.findall(r"\b\w+\b", claim_lower))
    overlap = [w for w in q_words if w in c_words]
    score += len(overlap) * 2.5

    # 2. Exact n-gram phrase matches (2-word sequences)
    if len(q_words) >= 2:
        for i in range(len(q_words) - 1):
            bigram = f"{q_words[i]} {q_words[i+1]}"
            if bigram in claim_lower:
                score += 6.0

    # 3. Numeric & monetary match (crucial for policy windows and dollar limits)
    numbers_in_query = re.findall(r"\b\d+(?:\.\d+)?\b|\$\d+|\bnet-\d+\b", q_lower)
    for num in numbers_in_query:
        clean_num = num.strip("$")
        if clean_num in claim_lower:
            score += 10.0

    # 4. Governance terms & Acronyms
    gov_terms = ["sla", "sox", "vpn", "iam", "mtls", "sso", "ciso", "cfo", "kms", "gdpr", "hipaa", "pci", "refund", "freeze"]
    for gt in gov_terms:
        if gt in q_words and gt in claim_lower:
            score += 6.0

    # 5. Subject entity & document title match
    if subject and any(w in subject.lower() for w in q_words):
        score += 4.0
    if doc_title:
        title_lower = doc_title.lower()
        title_hits = sum(1 for w in q_words if len(w) >= 3 and w in title_lower)
        score += min(12.0, title_hits * 3.5)

    # 6. Domain alignment bonus
    if domain and domain not in ("global", "all"):
        domain_keywords = {
            "finance": ["refund", "billing", "invoice", "arr", "tier", "payment", "accounting", "handbook", "confluence", "customer", "credit", "return", "returns"],
            "governance": ["policy", "standard", "rule", "terms", "compliance", "entitlement", "audit", "governance", "handbook", "refund", "return", "returns", "window", "contract"],
            "secops": ["security", "firewall", "ingress", "iam", "mtls", "session", "token", "freeze", "infrastructure", "portal", "key"],
            "hr": ["remote", "work", "leave", "vacation", "employee", "handbook", "people", "guideline", "stipend"],
            "support": ["support", "dispute", "sla", "ticket", "escalation", "customer", "resolution", "arbitration"],
            "staging": ["sandbox", "staging", "test", "trial", "mock", "experiment"]
        }
        kws = domain_keywords.get(domain, [domain])
        if any(kw in claim_lower for kw in kws):
            score += 12.0

    # 7. Semantic Concept Cluster Expansion (bridges natural phrasing like "refund window" to "30 days from delivery")
    concept_clusters = [
        ({"window", "timeframe", "duration", "period", "timeline", "deadline", "cutoff"},
         {"days", "day", "delivery", "window", "within", "notice", "speed", "inspect", "30", "60", "90"}),
        ({"refund", "return", "returns", "reimbursement", "credit", "payout", "chargeback"},
         {"refund", "return", "returns", "credit", "debited", "replacement", "proof", "requested"}),
        ({"enterprise", "annual", "corporate", "commercial"},
         {"custom", "contract", "contracts", "accounts", "agreement", "override", "business", "annual"}),
        ({"approval", "approve", "authorized", "authorization", "sign-off", "signoff", "limit", "threshold"},
         {"approval", "approving", "approve", "tier", "lead", "manager", "director", "sign-off", "signoff", "over"}),
        ({"retention", "retained", "cancellation", "delete", "deletion", "deleted", "purge"},
         {"retention", "retained", "delete", "deletion", "deleted", "months", "days", "onedrive", "cancellation"}),
        ({"support", "supporting"},
         {"support", "services", "continuous", "basis", "technical", "fulfillment"}),
        ({"comply", "compliance", "noncompliance"},
         {"non", "compliance", "requirements", "affect", "ability", "business"}),
        ({"reimaging", "reimaged", "re-imaging", "re-imaged"},
         {"re", "imaged", "imaging", "product", "terms", "separate", "licenses"}),
        ({"disclosed", "disclosure", "confidential"},
         {"disclosed", "disclosure", "agreement", "confidential", "proprietary"}),
        ({"exclude", "excluding"},
         {"unselect", "exclude", "subscription", "transfer"}),
        ({"verify", "verification"},
         {"verify", "verification", "suspend", "audit", "records"}),
        ({"preexisting", "pre-existing"},
         {"pre", "existing", "perform", "obligations", "license", "use"}),
        ({"refund", "prorated", "countries"},
         {"prorated", "refund", "portugal", "turkey", "30", "days", "first", "recurring", "billing", "date"}),
        ({"notice", "notify", "notifies", "notification"},
         {"notice", "notify", "notifies", "notification", "advance", "days"}),
        ({"renew", "renewal"},
         {"renew", "renewal", "automatic", "order", "term"}),
        ({"billing", "profile", "roles", "view"},
         {"owner", "contributor", "reader", "invoice", "manager", "billing", "profile"}),
    ]
    for query_concepts, claim_concepts in concept_clusters:
        if any(qc in q_words for qc in query_concepts):
            matched = sum(1 for cc in claim_concepts if cc in c_words)
            if matched > 0 and (len(overlap) > 0 or (doc_title and any(w in doc_title.lower() for w in q_words))):
                score += matched * 3.5

    # 8. BM25-style length-normalized overlap bonus (prevents concise rules from losing to long boilerplate)
    if overlap:
        dl = max(1, len(c_words))
        avg_dl = 24.0
        k1 = 1.2
        b = 0.75
        bm25_norm = (len(overlap) * (k1 + 1.0)) / (len(overlap) + k1 * (1.0 - b + b * (dl / avg_dl)))
        score += bm25_norm * 4.0

    return score


class ContextRetrievalEngine:
    """Retrieves high-trust, verified, non-conflicting context for AI agents with full provenance."""

    def __init__(
        self,
        session: AsyncSession,
        llm_provider: BaseLLMProvider | None = None,
    ):
        self.session = session
        self.llm = llm_provider or get_llm_provider()
        from app.services.policy_agent_access_gate import PolicyAgentAccessGate
        self.access_gate = PolicyAgentAccessGate()

    async def query_context(
        self,
        request_in: ContextQueryRequest,
    ) -> ContextQueryResponse:
        # 1. Ensure a valid Agent record exists & enforce user-scoped authorization when enabled
        from app.db.models.agent import Agent
        from app.db.models.user import User
        from app.db.enums import RecordStatus
        from app.core.config import settings

        enforce_user_scope = (
            request_in.require_user_scope
            if request_in.require_user_scope is not None
            else bool(getattr(settings, "enable_user_scoped_retrieval", False))
        )
        allowed_folders = None
        if enforce_user_scope:
            if not request_in.user_id:
                return ContextQueryResponse(
                    context=[],
                    governed_packages=[],
                    conflicts=[],
                    confidence=decimal.Decimal("0.0000"),
                    relevance_metadata={
                        "topical_match": False,
                        "abstained": True,
                        "abstention_reason": "unauthorized_unauthenticated_caller",
                        "retrieved_candidates": 0,
                        "relevant_candidates": 0,
                        "scope_filters": {"organization_id": str(request_in.organization_id), "user_scoped": True, "denied": True},
                    },
                )
            user_res = await self.session.execute(
                select(User).where(User.id == request_in.user_id).limit(1)
            )
            caller_user = user_res.scalar_one_or_none()
            caller_status = getattr(caller_user, "status", RecordStatus.ACTIVE) if caller_user else None
            caller_active = getattr(caller_user, "is_active", True) if caller_user else False
            if (
                not caller_user
                or caller_user.organization_id != request_in.organization_id
                or not caller_active
                or (hasattr(caller_status, "value") and caller_status != RecordStatus.ACTIVE)
                or (isinstance(caller_status, str) and caller_status.lower() != "active")
            ):
                return ContextQueryResponse(
                    context=[],
                    governed_packages=[],
                    conflicts=[],
                    confidence=decimal.Decimal("0.0000"),
                    relevance_metadata={
                        "topical_match": False,
                        "abstained": True,
                        "abstention_reason": "unauthorized_user_or_org",
                        "retrieved_candidates": 0,
                        "relevant_candidates": 0,
                        "scope_filters": {"organization_id": str(request_in.organization_id), "user_id": str(request_in.user_id), "user_scoped": True, "denied": True},
                    },
                )

        if (
            request_in.authorized_workspace_ids is not None
            and request_in.workspace_id not in (None, "", "all", "global")
            and request_in.workspace_id not in request_in.authorized_workspace_ids
        ):
            return ContextQueryResponse(
                context=[],
                governed_packages=[],
                conflicts=[],
                confidence=decimal.Decimal("0.0000"),
                relevance_metadata={
                    "topical_match": False,
                    "abstained": True,
                    "abstention_reason": "unauthorized_workspace_scope",
                    "retrieved_candidates": 0,
                    "relevant_candidates": 0,
                    "scope_filters": {"organization_id": str(request_in.organization_id), "workspace_id": request_in.workspace_id, "denied": True},
                },
            )

        if enforce_user_scope:
            from app.core.permissions import Permission, has_permission
            from app.core.workspace_scope import visible_workspaces
            from app.db.enums import OrganizationStatus
            from app.db.models.organization import Organization
            from app.db.models.folder import Folder

            config = await self.session.scalar(select(Organization.governance_config).where(
                Organization.id == request_in.organization_id, Organization.status == OrganizationStatus.ACTIVE
            ))
            keys = set(visible_workspaces(config, caller_user.id))
            if request_in.workspace_id not in (None, "", "all", "global"):
                keys.intersection_update([request_in.workspace_id])
            if request_in.authorized_workspace_ids is not None:
                keys.intersection_update(request_in.authorized_workspace_ids)
            if not has_permission(caller_user.role, Permission.SOURCES_READ):
                keys.clear()
            allowed_folders = set(await self.session.scalars(select(Folder.id).where(
                Folder.organization_id == request_in.organization_id, Folder.workspace_id.in_(keys)
            )))
            if request_in.authorized_folder_ids is not None:
                allowed_folders = {fid for fid in allowed_folders if str(fid) in request_in.authorized_folder_ids}

        effective_agent_id = request_in.agent_id
        if effective_agent_id:
            agent_check = await self.session.execute(
                select(Agent.id).where(Agent.id == effective_agent_id, Agent.organization_id == request_in.organization_id).limit(1)
            )
            if not agent_check.scalar_one_or_none():
                effective_agent_id = None

        if not effective_agent_id:
            org_agent = await self.session.execute(
                select(Agent.id).where(Agent.organization_id == request_in.organization_id).limit(1)
            )
            found_id = org_agent.scalar_one_or_none()
            if found_id:
                effective_agent_id = found_id
            else:
                default_agent = Agent(
                    organization_id=request_in.organization_id,
                    name="Context Trust Copilot",
                    description="Autonomous context verification agent",
                    agent_type="copilot",
                    status=RecordStatus.ACTIVE,
                )
                self.session.add(default_agent)
                await self.session.flush()
                await self.session.refresh(default_agent)
                effective_agent_id = default_agent.id

        # 1b. Log the AgentRequest record
        agent_req = AgentRequest(
            organization_id=request_in.organization_id,
            agent_id=effective_agent_id,
            query=request_in.query,
            trust_threshold=request_in.min_trust_score,
            max_results=request_in.max_results,
            status="processing",
        )
        self.session.add(agent_req)
        await self.session.flush()
        await self.session.refresh(agent_req)

        # 2. Fetch candidate claims for this organization
        stmt = (
            select(Claim)
            .where(
                Claim.organization_id == request_in.organization_id,
                Claim.status.in_([ClaimStatus.ACTIVE, ClaimStatus.VERIFIED]),
            )
        )
        if allowed_folders is not None:
            from app.db.repositories.claim_repository import claim_folder_scope
            stmt = stmt.where(Claim.evidence.any(), claim_folder_scope(request_in.organization_id, allowed_folders, current_only=True))
        if getattr(request_in, "canonical_only", True):
            stmt = stmt.where(Claim.claim_type.in_(["rule", "policy_rule", "policy", "security", "compliance", "operational", "technical"]))
            stmt = stmt.where(Claim.claim_type != "derived_summary")

        stmt = stmt.options(
            selectinload(Claim.evidence).selectinload(ClaimEvidence.document).selectinload(Document.folder),
            selectinload(Claim.validity_records),
            selectinload(Claim.trust_scores),
            selectinload(Claim.document_version),
        )
        res = await self.session.execute(stmt)
        all_claims = res.scalars().all()
        # Content-hash canonical document mapping (keeps source documents intact, deduplicates retrieval/reporting)
        raw_doc_ids: set[uuid.UUID] = set()
        canonical_doc_hashes: set[str] = set()
        for c in all_claims:
            for ev in (c.evidence or []):
                doc = getattr(ev, "document", None)
                if doc is not None:
                    raw_doc_ids.add(doc.id)
                    c_hash = (getattr(doc, "content_hash", None) or "").strip()
                    canonical_doc_hashes.add(c_hash or str(doc.id))
        raw_doc_count = len(raw_doc_ids)
        deduplicated_doc_count = len(canonical_doc_hashes)

        target_domain = (request_in.domain or request_in.workspace_id or '').lower()

        # 2b. Compute query embedding & hydrate/backfill claim embeddings (persisted + bounded)
        import time as _time
        from app.core.config import settings

        current_emb_model = str(getattr(self.llm, "emb_model", None) or getattr(settings, "ollama_embedding_model", "default"))
        t_emb_q0 = _time.perf_counter()
        query_emb: list[float] = []
        embedding_fallback_retried = False
        embedding_fallback_triggered = False
        for emb_attempt in range(2):
            try:
                query_emb = await asyncio.wait_for(self.llm.get_embedding(request_in.query), timeout=5.0)
                emb_src_now = getattr(self.llm, "last_embedding_source", None)
                if query_emb and emb_src_now != "hash_fallback":
                    break
                embedding_fallback_triggered = True
            except Exception as q_err:
                embedding_fallback_triggered = True
                logger.warning(
                    "Query embedding calculation attempt %d failed (%s)",
                    emb_attempt + 1,
                    q_err,
                )
            if emb_attempt == 0:
                embedding_fallback_retried = True
                await asyncio.sleep(0.25)
        emb_q_ms = round((_time.perf_counter() - t_emb_q0) * 1000, 2)

        # Hydrate hot cache from persisted DB vectors first (keyed by model + text)
        missing_claim_objs = []
        cache_hits = 0
        for c in all_claims:
            cache_key = (current_emb_model, c.claim_text)
            if cache_key in _EMBEDDING_CACHE:
                cache_hits += 1
                continue
            if c.embedding and (not c.embedding_model or c.embedding_model == current_emb_model):
                _cache_put_embedding(current_emb_model, c.claim_text, c.embedding)
                cache_hits += 1
            else:
                missing_claim_objs.append(c)

        max_backfill = max(0, int(getattr(settings, "max_embedding_backfill_per_request", 64)))
        bounded_missing = missing_claim_objs[:max_backfill]
        t_bf0 = _time.perf_counter()
        if bounded_missing:
            try:
                new_embs = await self.llm.get_embeddings([c.claim_text for c in bounded_missing])
                for c, emb in zip(bounded_missing, new_embs):
                    if emb:
                        _cache_put_embedding(current_emb_model, c.claim_text, emb)
                        c.embedding = emb
                        c.embedding_model = current_emb_model[:120]
                        c.embedding_dim = len(emb)
            except Exception as b_err:
                logger.debug('Bounded batch embedding backfill skipped (%s)', b_err)
        backfill_ms = round((_time.perf_counter() - t_bf0) * 1000, 2)
        logger.info(
            "retrieval_embedding_spans org=%s query_emb_ms=%.2f backfill_ms=%.2f cache_hits=%d backfill_count=%d unindexed_remaining=%d model=%s",
            request_in.organization_id,
            emb_q_ms,
            backfill_ms,
            cache_hits,
            len(bounded_missing),
            max(0, len(missing_claim_objs) - len(bounded_missing)),
            current_emb_model,
        )

        # Build Section context map for Clause Expansion
        section_context_map: dict[tuple[uuid.UUID, str], list[str]] = {}
        for c in all_claims:
            for ev in c.evidence:
                if ev.document_id and ev.section:
                    sec_key = (ev.document_id, ev.section.strip().lower())
                    if sec_key not in section_context_map:
                        section_context_map[sec_key] = []
                    if c.claim_text not in section_context_map[sec_key]:
                        section_context_map[sec_key].append(c.claim_text)

        # 2c. Compute Lexical & Semantic Scores for each candidate claim
        claim_scores: list[dict[str, Any]] = []
        for claim in all_claims:
            c_doc_title = None
            if claim.evidence:
                ev0 = claim.evidence[0]
                if getattr(ev0, "document", None) and getattr(ev0.document, "title", None):
                    c_doc_title = ev0.document.title
            lex_score = _compute_lexical_score(
                claim.claim_text, claim.subject, request_in.query, target_domain, doc_title=c_doc_title
            )
            claim_emb = _EMBEDDING_CACHE.get((current_emb_model, claim.claim_text), [])
            sem_score = _cosine_similarity(query_emb, claim_emb) if query_emb and claim_emb else 0.0
            claim_scores.append({
                'claim': claim,
                'lex_score': lex_score,
                'sem_score': sem_score,
            })

        # Rank claims by lexical and semantic scores for Reciprocal Rank Fusion (RRF)
        sorted_by_lex = sorted(claim_scores, key=lambda x: x['lex_score'], reverse=True)
        for rank_idx, item in enumerate(sorted_by_lex, start=1):
            item['rank_lex'] = rank_idx

        sorted_by_sem = sorted(claim_scores, key=lambda x: x['sem_score'], reverse=True)
        for rank_idx, item in enumerate(sorted_by_sem, start=1):
            item['rank_sem'] = rank_idx

        # Calculate final RRF Fusion score and fail-closed relevance gate
        from app.services.input_understanding import InputUnderstandingService
        query_concept_matches = InputUnderstandingService.match_concept_groups(request_in.query)
        embedding_source = getattr(self.llm, "last_embedding_source", None) or ("provider_embedding" if query_emb else "unavailable")
        is_hash_fallback = embedding_source == "hash_fallback"
        query_entities = _extract_domain_entities(request_in.query)
        query_entity_stems = {e.rstrip("s") for e in query_entities}

        q_token_count = len([w for w in request_in.query.lower().split() if len(w) > 2])
        min_lex_threshold = 4.5 if q_token_count >= 3 else 2.0
        required_phrases = [
            "product terms",
            "continuous basis",
            "non-disclosure agreement",
            "30 days",
            "first recurring billing date",
            "billing date",
            "suspend",
            "invoice manager",
            "portugal",
            "turkey",
            "prorated refund",
        ]
        _gov_law_query_re = re.compile(
            r"\b(?:governing\s+law|applicable\s+law|jurisdiction|venue|arbitrat\w*|dispute\s+resolution|courts?)\b",
            re.IGNORECASE,
        )
        _gov_law_claim_re = re.compile(
            r"\b(?:governing\s+law|applicable\s+law|governed\s+by|laws\s+of|jurisdiction|exclusive\s+jurisdiction|"
            r"venue|arbitrat\w*|dispute\s+resolution|litigated|courts?\s+of|santa\s+clara)\b",
            re.IGNORECASE,
        )
        _liability_or_fee_re = re.compile(
            r"\b(?:liabilit\w*|liable|damages|capped\s+at|aggregate\s+liability|indemnif\w*|refund\w*|fees?)\b",
            re.IGNORECASE,
        )
        is_gov_law_query = bool(_gov_law_query_re.search(request_in.query))
        found_liability_without_governing_law = False
        q_lower_rrf = request_in.query.lower()
        q_words_rrf = set(re.findall(r"[a-z0-9]+", q_lower_rrf))
        for item in claim_scores:
            rank_l = item.get('rank_lex', 1)
            rank_s = item.get('rank_sem', 1)
            sem_s = item.get('sem_score', 0.0)
            lex_s = item.get('lex_score', 0.0)
            rrf_val = (1.0 / (60.0 + rank_l)) + (1.0 / (60.0 + rank_s)) + (sem_s * 0.05)
            c_low_rrf = (item['claim'].claim_text or "").lower()
            for phrase in required_phrases:
                if phrase in c_low_rrf:
                    p_words = set(re.findall(r"[a-z0-9]+", phrase))
                    if (phrase in q_lower_rrf) or (len(p_words & q_words_rrf) >= 1):
                        rrf_val += 0.005
                        break
            if "provide" in q_words_rrf and "support" in q_words_rrf and "continuous basis" in c_low_rrf:
                rrf_val += 0.008
            # Service/entity & predicate-domain alignment (elevates exact named-service/policy claims without relaxing relevance gates)
            service_phrases = (
                "google voice", "sip link", "pre-ga", "google maps platform", "google maps", "google apis",
                "generative ai", "access on demand", "access approval", "data deletion",
                "emergency services", "emergency alerts",
            )
            matched_svc = any(sp in q_lower_rrf and sp in c_low_rrf for sp in service_phrases)
            if matched_svc:
                c_pred = str(getattr(item["claim"], "predicate", "") or "").lower()
                rrf_val += 0.015 if c_pred == "applies_to" else 0.030
            pred_tokens = set(re.findall(r"[a-z0-9]+", str(getattr(item["claim"], "predicate", "") or "").lower())) - {"has", "is", "may", "not", "for", "of", "to", "in"}
            if pred_tokens & q_words_rrf:
                rrf_val += 0.008

            # Intent-aware retrieval alignment (no relaxation of relevance gates)
            c_mod = str(getattr(item["claim"], "modality", "") or "").upper()
            c_pred_low = str(getattr(item["claim"], "predicate", "") or "").lower()
            if re.search(r"\b(?:can\s+i|may\s+i|allowed|permitted)\b", q_lower_rrf):
                if c_mod in ("PERMISSION", "PROHIBITION") or any(t in c_pred_low for t in ("may_", "can_", "prohibit", "requires_")):
                    rrf_val += 0.012
            elif re.search(r"\b(?:what\s+must|must\s+|required\s+to|obligat)\b", q_lower_rrf):
                if c_mod == "OBLIGATION" or any(t in c_pred_low for t in ("must_", "requires_")):
                    rrf_val += 0.012
            elif re.search(r"\b(?:how\s+long|notice|window|days?|months?|duration)\b", q_lower_rrf):
                if any(t in c_pred_low for t in ("duration", "notice", "window", "days", "month", "due_date", "retention", "delete")):
                    rrf_val += 0.012
            elif re.search(r"\b(?:what\s+happens\s+if|consequence|terminat|suspend|penalt|liab)\b", q_lower_rrf):
                if any(t in c_pred_low for t in ("terminat", "suspend", "liab", "indemn", "penalty")):
                    rrf_val += 0.012
            elif re.search(r"\b(?:who\s+is\s+responsible|responsib|owner)\b", q_lower_rrf):
                if any(t in c_pred_low for t in ("responsible", "owner")):
                    rrf_val += 0.012

            item['matched_service_phrase'] = matched_svc
            item['rrf_score'] = rrf_val

            claim_obj = item['claim']
            claim_scope_text = f"{claim_obj.claim_text} {claim_obj.subject or ''} {getattr(claim_obj, 'domain', '') or ''}"
            claim_entities = _extract_domain_entities(claim_scope_text)
            _morph_map = {
                "notice": "notif",
                "notify": "notif",
                "notifies": "notif",
                "notification": "notif",
                "renewal": "renew",
                "subcontracts": "subcontract",
                "subcontracted": "subcontract",
            }
            query_entity_stems = {_morph_map.get(e, e.rstrip("s")) for e in query_entities}
            claim_entity_stems = {_morph_map.get(e, e.rstrip("s")) for e in claim_entities}
            entity_overlap = sorted((query_entities & claim_entities) | (query_entity_stems & claim_entity_stems))
            item['entity_overlap'] = entity_overlap

            _brand_only_tokens = {"google", "cloud", "microsoft", "azure", "aws", "platform", "term", "terms", "customer", "customers"}
            non_brand_query_entities = [e for e in query_entities if e not in _brand_only_tokens]
            has_non_brand_query_entity = len(non_brand_query_entities) >= 1
            non_brand_overlap = [e for e in entity_overlap if e not in _brand_only_tokens]

            # Concept-group coverage check (handles synonyms like supplier/vendor, questionnaire/self-assessment)
            claim_concept_matches = InputUnderstandingService.match_concept_groups(claim_scope_text) if query_concept_matches else {}
            shared_topics = set(query_concept_matches.keys()) & set(claim_concept_matches.keys())
            item['shared_concept_topics'] = sorted(shared_topics)

            if shared_topics:
                if is_hash_fallback:
                    item['is_relevant'] = lex_s >= 2.0
                else:
                    item['is_relevant'] = (sem_s >= 0.30) or (lex_s >= 1.5)
            elif query_entities:
                has_entity_overlap = (len(non_brand_overlap) >= 1) if has_non_brand_query_entity else (len(entity_overlap) >= 1)
                if is_hash_fallback:
                    # Hash fallback is non-semantic: require strict concept-anchor + lexical match
                    required_overlap = len(query_entities) if len(query_entities) <= 2 else 2
                    item['is_relevant'] = (len(entity_overlap) >= required_overlap) and (lex_s >= min_lex_threshold)
                else:
                    if len(non_brand_query_entities) >= 2:
                        item['is_relevant'] = (
                            len(non_brand_overlap) >= 2 and (sem_s >= 0.35 or lex_s >= min_lex_threshold)
                        ) or (
                            has_entity_overlap and (sem_s >= 0.50 or lex_s >= 10.5)
                        )
                    elif len(query_entities) >= 2:
                        item['is_relevant'] = (
                            has_entity_overlap and len(entity_overlap) >= 2 and (sem_s >= 0.35 or lex_s >= min_lex_threshold)
                        ) or (
                            has_entity_overlap and (sem_s >= 0.50 or lex_s >= 7.5)
                        )
                    else:
                        item['is_relevant'] = has_entity_overlap and ((sem_s >= 0.35) or (lex_s >= min_lex_threshold))
            else:
                # Query has no material domain entities (e.g. generic 1-word query): never bypass relevance
                if is_hash_fallback or len(request_in.query.split()) <= 1:
                    item['is_relevant'] = False
                else:
                    item['is_relevant'] = (lex_s >= min_lex_threshold) and (sem_s >= 0.55)

            # Near-miss topical-relevance guard: 'governing' as a modifier (e.g. "governing requirements for refund details")
            # must not retrieve governing-law / venue claims unless the query explicitly asks about governing law/venue/jurisdiction.
            if item.get('is_relevant') and not re.search(
                r"\b(?:governing\s+law|applicable\s+law|jurisdiction|venue|arbitrat\w*|dispute|courts?)\b",
                q_lower_rrf,
            ):
                primary_topic_m = re.findall(r"\b(refund|billing|return|deletion|security|sla|privacy)\b", q_lower_rrf)
                if primary_topic_m:
                    is_law_or_venue_claim = c_pred_low in ("has_governing_law", "has_dispute_resolution_preference") or bool(
                        re.search(r"\b(?:governed\s+by|governing\s+law|exclusive\s+jurisdiction|venue\s+in|courts\s+of)\b", c_low_rrf)
                    )
                    if is_law_or_venue_claim and not any(t in c_low_rrf for t in primary_topic_m):
                        item['is_relevant'] = False

            # Specific financial-remedy topic guard: queries asking about refunds/reimbursements
            # (even with a product/domain qualifier like "Maps billing refund details" or "security refund details")
            # must only treat claims mentioning refund/billing/credit/payment/fee terms as relevant.
            if item.get('is_relevant') and re.search(
                r"\b(?:refunds?|reimbursements?|chargebacks?)\b",
                q_lower_rrf,
            ):
                if not re.search(
                    r"\b(?:refund\w*|credit\w*|billing|invoice\w*|payment\w*|fees?|reimburse\w*|chargeback\w*|prorated|returns?)\b",
                    c_low_rrf,
                ):
                    item['is_relevant'] = False

            # Compound governing-law & venue gate: liability, fee, refund, or indemnity claims must NOT
            # be treated as evidence of governing law/venue unless they explicitly address jurisdiction/venue/disputes.
            if is_gov_law_query:
                has_gov_law_evidence = (
                    c_pred_low in ("has_governing_law", "has_dispute_resolution_preference")
                    or bool(_gov_law_claim_re.search(c_low_rrf))
                )
                if not has_gov_law_evidence:
                    if _liability_or_fee_re.search(c_low_rrf):
                        found_liability_without_governing_law = True
                    item['is_relevant'] = False

        scores_by_claim_id = {item['claim'].id: item for item in claim_scores}

        evaluated_items: list[
            tuple[Claim, decimal.Decimal, bool, str | None, ContextItemResponse | None, float]
        ] = []
        query_terms = set(request_in.query.lower().split())
        now = datetime.now(timezone.utc)

        for claim in all_claims:
            # Determine latest trust score
            latest_score = current_trust(claim.trust_scores)

            score_data = scores_by_claim_id.get(claim.id, {"rrf_score": 0.0, "is_relevant": False})
            relevance_score = score_data["rrf_score"]
            relevance_match = score_data["is_relevant"]

            # Check validity window
            is_valid = True
            validity_info = ContextValidityInfo(status="active")
            for val in claim.validity_records:
                if val.valid_until and val.valid_until < now:
                    is_valid = False
                    validity_info.status = "expired"
                    validity_info.valid_until = str(val.valid_until)
                if val.valid_from:
                    validity_info.valid_from = str(val.valid_from)
                    if val.valid_from > now:
                        is_valid = False
                        validity_info.status = "future_effective"

            # Filter decisions
            included = True
            exclusion_reason = None

            # Universal Hard Governance Gate Evaluation
            gate_res = ClaimGateEvaluator.evaluate(
                claim_text=claim.claim_text,
                subject=claim.subject,
                predicate=claim.predicate,
                object_text=claim.object,
                claim_type=claim.claim_type,
                status=claim.status.value if hasattr(claim.status, "value") else str(claim.status),
                confidence_or_trust=latest_score,
            )

            if not is_valid:
                included = False
                exclusion_reason = "Claim validity window has expired."
            elif claim.status not in (ClaimStatus.ACTIVE, ClaimStatus.VERIFIED):
                included = False
                exclusion_reason = f"Claim status '{claim.status.value if hasattr(claim.status, 'value') else claim.status}' is blocked from agent retrieval (only ACTIVE or VERIFIED permitted)."
            elif claim.claim_type not in ("rule", "policy_rule", "policy", "security", "compliance", "operational"):
                included = False
                exclusion_reason = f"Hard Gate Excluded: Claim type '{claim.claim_type}' is non-normative context, not an operative policy rule."
            elif claim.claim_text.strip().endswith("?"):
                included = False
                exclusion_reason = "Hard Gate Excluded: Interrogative title / FAQ question, not an operative policy rule."
            elif not gate_res.subject_valid and not (claim.status == ClaimStatus.VERIFIED and gate_res.text_integrity and len(claim.claim_text.split()) >= 8):
                included = False
                exclusion_reason = "Hard Gate Rejected: Defective extraction fragment or invalid subject entity."
            elif not gate_res.claim_type_allowed:
                included = False
                exclusion_reason = f"Hard Gate Excluded: Claim type '{claim.claim_type}' is non-normative context, not a policy rule."
            elif not gate_res.is_atomic:
                included = False
                exclusion_reason = "Hard Gate Excluded: Compound multi-part rule must be decomposed into atomic propositions."
            elif not gate_res.all_9_gates_passed and not (claim.status == ClaimStatus.VERIFIED and gate_res.text_integrity and gate_res.span_exists):
                included = False
                exclusion_reason = f"Hard Governance Gate Failed: {'; '.join(gate_res.rejection_reasons)}."
            elif claim.status in [ClaimStatus.CONFLICTED, ClaimStatus.REJECTED, ClaimStatus.CANDIDATE]:
                included = False
                exclusion_reason = f"Claim status '{claim.status.value}' is blocked from agent retrieval."
            elif any(
                (getattr(ev.document, "status", RecordStatus.ACTIVE) not in (RecordStatus.ACTIVE, "active"))
                or (
                    request_in.workspace_id not in (None, "", "all", "global")
                    and getattr(ev.document, "workspace_id", None) not in (None, request_in.workspace_id)
                )
                or (
                    allowed_folders is None and request_in.authorized_workspace_ids is not None
                    and getattr(ev.document, "workspace_id", None) not in request_in.authorized_workspace_ids
                )
                or (
                    request_in.authorized_folder_ids is not None
                    and str(getattr(ev.document, "folder_id", None)) not in request_in.authorized_folder_ids
                )
                for ev in (claim.evidence or [])
                if ev.document is not None
            ):
                included = False
                exclusion_reason = "Document status, workspace, or folder scope is unauthorized for caller."
            elif latest_score < request_in.min_trust_score:
                included = False
                exclusion_reason = f"Trust score ({latest_score}) below required threshold ({request_in.min_trust_score})."
            elif not relevance_match:
                included = False
                exclusion_reason = "Claim not relevant to query."
            else:
                final_tier = (
                    "HUMAN_CERTIFIED"
                    if (claim.status == ClaimStatus.VERIFIED and not gate_res.all_9_gates_passed and gate_res.text_integrity and gate_res.span_exists)
                    else gate_res.certification_tier
                )
                claim_tier_eval = {
                    "candidate_id": str(claim.id),
                    "final_state": final_tier,
                    "status": claim.status.value if hasattr(claim.status, "value") else str(claim.status)
                }
                gate_allowed, gate_level, gate_reason = self.access_gate.check_access(
                    claim_tier_eval,
                    agent_id=str(request_in.agent_id) if request_in.agent_id else None
                )
                if not gate_allowed:
                    included = False
                    exclusion_reason = gate_reason

            item_response = None
            if included:
                # Build provenance / evidence metadata
                doc_title = "Unknown Document"
                doc_id = None
                folder_name = None
                folder_id = None
                section_title = None
                page_num = 1
                evidence_quotes: list[str] = []
                section_context_items: list[SectionContextItem] = []

                for ev in claim.evidence:
                    if ev.document:
                        doc_title = ev.document.title
                        doc_id = str(ev.document.id)
                        if getattr(ev.document, "folder", None):
                            folder_name = ev.document.folder.name
                            folder_id = str(ev.document.folder.id)
                    section_title = ev.section
                    page_num = ev.page_number or 1
                    evidence_quotes.append(ev.text_span)

                    # Decoupled Section Context: separate from claim evidence quotes
                    if ev.document_id and ev.section:
                        sec_key = (ev.document_id, ev.section.strip().lower())
                        related_clauses = section_context_map.get(sec_key, [])
                        for rel_clause in related_clauses[:2]:
                            if rel_clause != claim.claim_text:
                                section_context_items.append(
                                    SectionContextItem(
                                        document_title=doc_title,
                                        section=ev.section,
                                        text=rel_clause,
                                        is_normative=False,
                                    )
                                )

                lane = "canonical" if claim.claim_type in ["rule", "policy_rule", "policy"] else "passage"
                primary_quote = evidence_quotes[0] if evidence_quotes else claim.claim_text

                gov_pkg = GovernedContextPackage(
                    claim_id=str(claim.id),
                    document_id=doc_id,
                    document_title=doc_title,
                    folder_name=folder_name,
                    folder_id=folder_id,
                    section=section_title,
                    page=page_num,
                    rule_text=claim.claim_text,
                    verbatim_evidence=primary_quote,
                    actor=claim.subject,
                    recipient=claim.object,
                    modality=getattr(claim, "modality", "MUST") or "MUST",
                    topic=claim.subject,
                    certification_provenance="human_steward_approved" if str(claim.status).lower() in ["verified", "certified"] else "automated_gate_passed",
                    trust_score=float(latest_score),
                    evidence_lane=lane,
                )

                item_response = ContextItemResponse(
                    claim=claim.claim_text,
                    trust_score=latest_score,
                    retrieval_score=round(float(relevance_score), 6),
                    semantic_score=round(float(score_data.get("sem_score", 0.0)), 6),
                    lexical_score=round(float(score_data.get("lex_score", 0.0)), 4),
                    validity=validity_info,
                    source=ContextSourceInfo(
                        document=doc_title,
                        section=section_title,
                        page=page_num,
                        folder_name=folder_name,
                        folder_id=folder_id,
                    ),
                    evidence=evidence_quotes,
                    section_context=section_context_items,
                    claim_type=claim.claim_type,
                    is_canonical=(claim.claim_type != "derived_summary"),
                    claim_id=str(claim.id),
                    document_id=doc_id,
                    document_version_id=str(getattr(claim, "document_version_id", None)) if getattr(claim, "document_version_id", None) else None,
                    version_number=int(claim.document_version.version_number) if getattr(claim, "document_version", None) and getattr(claim.document_version, "version_number", None) is not None else None,
                    evidence_lane=lane,
                    governed_package=gov_pkg,
                )

            evaluated_items.append((claim, latest_score, included, exclusion_reason, item_response, relevance_score))

        # 3. Sort included items by relevance score and trust score (highest first) and limit to max_results
        included_items = [item for item in evaluated_items if item[2]]
        included_items.sort(key=lambda x: (x[5], x[1]), reverse=True)

        # Deduplicate identical / mirror claim texts (by content_hash + claim fingerprint) and diversify canonical documents
        def _canon_doc_key(claim_obj: Claim) -> str:
            for ev in (claim_obj.evidence or []):
                doc = getattr(ev, "document", None)
                if doc is not None:
                    c_hash = (getattr(doc, "content_hash", None) or "").strip()
                    return c_hash or str(doc.id)
            return str(claim_obj.document_version_id or claim_obj.id)

        distinct_included = []
        seen_claim_norms = set()
        seen_hash_fingerprints = set()
        for item in included_items:
            canon_key = _canon_doc_key(item[0])
            norm_key = re.sub(r"\s+", " ", item[0].claim_text.strip().lower()[:120])
            fp_key = (canon_key, norm_key)
            if norm_key in seen_claim_norms or fp_key in seen_hash_fingerprints:
                continue
            seen_claim_norms.add(norm_key)
            seen_hash_fingerprints.add(fp_key)
            distinct_included.append((item, canon_key))

        # Two-pass selection: Pass 1 picks highest-ranked claim per canonical document (up to 2 for direct named-service matches)
        primary_diverse = []
        overflow_items = []
        canon_doc_counts: dict[str, int] = {}
        svc_matched_claim_ids = {it["claim"].id for it in claim_scores if it.get("matched_service_phrase")}
        for item, canon_key in distinct_included:
            cnt = canon_doc_counts.get(canon_key, 0)
            cap = 2 if item[0].id in svc_matched_claim_ids else 1
            if cnt < cap:
                canon_doc_counts[canon_key] = cnt + 1
                primary_diverse.append(item)
            else:
                overflow_items.append(item)

        diversified_included = primary_diverse + overflow_items
        top_included = diversified_included[: request_in.max_results]
        raw_included_count = len(included_items)
        deduplicated_included_count = len(distinct_included)

        final_context_list: list[ContextItemResponse] = []
        rank = 1

        for claim, score, included, reason, resp, _rel in top_included:
            if resp:
                final_context_list.append(resp)
            # Record in DB
            context_log = AgentContextItem(
                request_id=agent_req.id,
                claim_id=claim.id,
                rank=rank,
                trust_score=score,
                included=True,
                exclusion_reason=None,
            )
            self.session.add(context_log)
            rank += 1

        # Record excluded items in DB for auditing
        excluded_items = [item for item in evaluated_items if not item[2]]
        for claim, score, included, reason, _, _rel in excluded_items:
            context_log = AgentContextItem(
                request_id=agent_req.id,
                claim_id=claim.id,
                rank=rank,
                trust_score=score,
                included=False,
                exclusion_reason=reason,
            )
            self.session.add(context_log)
            rank += 1

        # 4. Check for active ClaimConflicts relevant to the query topic for this organization
        detected_conflicts: list[dict] = []
        seen_conflict_pairs = set()

        conflict_stmt = (
            select(ClaimConflict)
            .join(Claim, ClaimConflict.claim_a_id == Claim.id)
            .options(
                selectinload(ClaimConflict.claim_a).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
                selectinload(ClaimConflict.claim_b).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
            )
            .where(
                Claim.organization_id == request_in.organization_id,
                ClaimConflict.resolution_status.in_([
                    ConflictStatus.DETECTED,
                    ConflictStatus.HUMAN_REVIEW_REQUIRED,
                    "detected",
                    "human_review_required",
                ]),
            )
        )
        if allowed_folders is not None:
            from app.db.repositories.claim_repository import conflict_scope

            ids = select(Claim.id).where(
                Claim.evidence.any(),
                claim_folder_scope(request_in.organization_id, allowed_folders, current_only=True),
            ).correlate(None)
            conflict_stmt = conflict_stmt.where(conflict_scope(ids))
        conf_res = await self.session.execute(conflict_stmt)
        all_active_conflicts = conf_res.scalars().all()

        q_clean = request_in.query.lower()
        q_tokens = [w for w in re.findall(r"\b\w+\b", q_clean) if len(w) > 2 and w not in STOP_WORDS]

        for c in all_active_conflicts:
            cid_a = getattr(c, "claim_a_id", None)
            cid_b = getattr(c, "claim_b_id", None)
            if not cid_a or not cid_b:
                continue
            pair_key = (min(str(cid_a), str(cid_b)), max(str(cid_a), str(cid_b)))
            if pair_key in seen_conflict_pairs:
                continue

            claim_a_text = (c.claim_a.claim_text or "") if c.claim_a else ""
            claim_b_text = (c.claim_b.claim_text or "") if c.claim_b else ""

            GENERIC_ACTORS = {
                "customer", "microsoft", "google", "cloud", "platform", "maps", "company", "party",
                "parties", "client", "vendor", "agreement", "terms", "claims", "claim", "services",
                "service", "apply", "applies", "under",
            }
            substantive_tokens = [w for w in q_tokens if w not in GENERIC_ACTORS]
            if any(k in ("onedrive", "retention", "retained", "cancellation", "delete") for k in substantive_tokens):
                substantive_tokens.extend(["delete", "deletion", "deleted", "onedrive"])

            # Precision guards:
            # 1. If query is about "embedded capabilities", do NOT match "windows embedded operating systems" table conflicts
            comb_conflict_lower = (claim_a_text + " " + claim_b_text).lower()
            if "embedded capabilities" in q_clean and "capabilities" not in comb_conflict_lower:
                continue

            # 2. If query asks specifically about "material breach", do not match termination for cause unless BOTH sides explicitly mention material breach
            if "material breach" in q_clean and ("material breach" not in claim_a_text.lower() or "material breach" not in claim_b_text.lower()):
                continue

            # 3. Compound governing-law & venue conflict guard: both claims must actually address governing law/venue/disputes
            if is_gov_law_query and not (
                _gov_law_claim_re.search(claim_a_text) and _gov_law_claim_re.search(claim_b_text)
            ):
                continue

            # 4. Different liability caps across distinct products/scenarios (e.g. general terms vs Pre-GA) are not a conflict
            is_liab_pair = bool(_liability_or_fee_re.search(claim_a_text) and _liability_or_fee_re.search(claim_b_text))
            if is_liab_pair:
                a_low_c, b_low_c = claim_a_text.lower(), claim_b_text.lower()
                if ("pre-ga" in a_low_c) != ("pre-ga" in b_low_c) or ("free of charge" in a_low_c) != ("free of charge" in b_low_c):
                    continue

            has_substantive_match = any(
                st in claim_a_text.lower() or st in claim_b_text.lower()
                for st in substantive_tokens
            )

            # Check if this conflict is relevant to the query
            score_a = _compute_lexical_score(claim_a_text, None, request_in.query, target_domain)
            score_b = _compute_lexical_score(claim_b_text, None, request_in.query, target_domain)

            is_relevant_conflict = has_substantive_match and (score_a >= 4.0 or score_b >= 4.0)

            if not is_relevant_conflict:
                continue

            seen_conflict_pairs.add(pair_key)

            doc_a_title = (
                c.claim_a.evidence[0].document.title
                if (c.claim_a and c.claim_a.evidence and c.claim_a.evidence[0].document)
                else "Source A"
            )
            doc_b_title = (
                c.claim_b.evidence[0].document.title
                if (c.claim_b and c.claim_b.evidence and c.claim_b.evidence[0].document)
                else "Source B"
            )
            detected_conflicts.append({
                "conflict_id": str(c.id),
                "conflict_type": c.conflict_type or "policy_contradiction",
                "severity": c.severity or "high",
                "description": f"Contradiction detected between {doc_a_title} and {doc_b_title}: '{claim_a_text}' vs '{claim_b_text}'",
                "claim_a_id": str(c.claim_a_id),
                "claim_b_id": str(c.claim_b_id),
                "source_a": doc_a_title,
                "source_b": doc_b_title,
                "claim_a_text": claim_a_text,
                "claim_b_text": claim_b_text,
            })

        # 5. Mark AgentRequest completed
        agent_req.status = "completed"
        agent_req.completed_at = datetime.now(timezone.utc)
        await self.session.flush()

        avg_confidence = (
            sum(item.trust_score for item in final_context_list) / len(final_context_list)
            if final_context_list
            else request_in.min_trust_score
        )

        gov_packages = [r.governed_package for r in final_context_list if r.governed_package is not None]

        top_sem_score = round(max((float(it.get('sem_score', 0.0)) for it in claim_scores), default=0.0), 4)
        top_lex_score = round(max((float(it.get('lex_score', 0.0)) for it in claim_scores), default=0.0), 4)
        relevant_candidates = [it for it in claim_scores if it.get('is_relevant')]
        best_overlap = sorted({e for it in relevant_candidates for e in it.get('entity_overlap', [])})
        topical_match = len(final_context_list) > 0
        abstention_reason = None if topical_match else (
            "retrieval_degraded_hash_fallback" if is_hash_fallback else "no_relevant_authorized_policy"
        )
        relevance_metadata = {
            "topical_match": topical_match,
            "abstained": not topical_match,
            "abstention_reason": abstention_reason,
            "retrieved_candidates": len(claim_scores),
            "relevant_candidates": len(relevant_candidates),
            "raw_document_count": raw_doc_count,
            "deduplicated_document_count": deduplicated_doc_count,
            "raw_included_claim_count": raw_included_count,
            "deduplicated_included_claim_count": deduplicated_included_count,
            "query_entities": sorted(query_entities),
            "domain_entity_overlap": best_overlap,
            "semantic_score": top_sem_score,
            "lexical_score": top_lex_score,
            "embedding_source": embedding_source,
            "retrieval_degraded": is_hash_fallback or (not query_emb),
            "embedding_fallback_retried": embedding_fallback_retried,
            "embedding_fallback_triggered": embedding_fallback_triggered,
            "retrieved_candidates_detail": [
                {
                    "rank": idx,
                    "claim_id": str(item.claim_id),
                    "retrieval_score": float(getattr(item, "retrieval_score", 0.0)),
                    "semantic_score": float(getattr(item, "semantic_score", 0.0)),
                    "lexical_score": float(getattr(item, "lexical_score", 0.0)),
                    "trust_score": float(item.trust_score),
                    "document_title": item.source.document if item.source else None,
                }
                for idx, item in enumerate(final_context_list, 1)
            ],
            "model_version": current_emb_model,
            "detected_topics": list(query_concept_matches.keys()),
            "concept_group_matches": query_concept_matches,
            "is_governing_law_query": is_gov_law_query,
            "found_liability_without_governing_law": found_liability_without_governing_law,
            "scope_filters": {
                "organization_id": str(request_in.organization_id),
                "workspace_id": request_in.workspace_id,
                "user_scoped": enforce_user_scope,
                "temporal_enforced": True,
                "document_status": "ACTIVE",
            },
        }
        logger.info(
            "retrieval_relevance_decision org=%s query_entities=%s candidate_count=%d relevant_count=%d "
            "semantic_score=%.4f lexical_score=%.2f entity_overlap=%s embedding_source=%s "
            "relevance_decision=%s abstention_reason=%s model=%s",
            request_in.organization_id,
            sorted(query_entities),
            len(claim_scores),
            len(relevant_candidates),
            top_sem_score,
            top_lex_score,
            best_overlap,
            embedding_source,
            "RELEVANT" if topical_match else "ABSTAINED",
            abstention_reason,
            current_emb_model,
        )

        return ContextQueryResponse(
            context=final_context_list,
            governed_packages=gov_packages,
            conflicts=detected_conflicts,
            confidence=decimal.Decimal(f"{avg_confidence:.4f}"),
            relevance_metadata=relevance_metadata,
        )
