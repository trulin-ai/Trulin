import asyncio
import decimal
import logging
import re
import time
import uuid
from typing import Any
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.workspace_scope import visible_workspaces
from app.db.models.organization import Organization
from app.db.repositories.chat_repository import ChatRepository
from app.decision_engine.evaluator import DecisionEvaluator
from app.llm.factory import get_llm_provider
from app.retrieval.engine import ContextRetrievalEngine
from app.schemas.context import ContextQueryRequest
from app.schemas.decision import DecisionActor, DecisionContextItem, DecisionEvaluateRequest
from app.services.answer_verifier import AnswerVerifier
from app.services.context_resolver import ConversationContextResolver

logger = logging.getLogger(__name__)


class ChatService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = ChatRepository(session)
        self.llm = get_llm_provider()
        self.resolver = ConversationContextResolver(self.llm)

    @staticmethod
    def generate_smart_title(query: str, fallback: str = "New Conversation") -> str:
        if not query or not query.strip():
            return fallback

        import re
        text = query.strip()
        text = re.sub(r"\[Attached Document:[^\]]+\]", "", text, flags=re.IGNORECASE)
        text = re.sub(r"```[\s\S]*?```", "", text)
        text = text.strip()

        prefixes = [
            r"^(?:can\s+(?:you|we|i)\s+(?:please\s+)?(?:tell\s+me\s+about|explain|check|verify|give\s+me|show\s+me|help\s+me\s+with))\s*",
            r"^(?:could\s+(?:you|we|i)\s+(?:please\s+)?(?:tell\s+me\s+about|explain|check|verify|give\s+me|show\s+me))\s*",
            r"^(?:what\s+(?:is|are|does|do)\s+(?:the|our|your)?\s*(?:policy|rules?|guidelines?|standard|requirements?|procedure)\s+(?:for|about|on|regarding)?)\s*",
            r"^(?:what\s+(?:is|are|does|do)\s+(?:the|our|your)?)\s*",
            r"^(?:tell\s+me\s+(?:about|regarding))\s*",
            r"^(?:explain\s+(?:the|our|how)?)\s*",
            r"^(?:how\s+(?:do|can|does|should)\s+(?:we|i|a\s+user)?)\s*",
            r"^(?:is\s+it\s+(?:allowed|permitted|possible)\s+to)\s*",
            r"^(?:am\s+i\s+(?:allowed|permitted)\s+to)\s*",
            r"^(?:can\s+(?:i|we|an\s+agent)\s+)\s*",
            r"^(?:please\s+)\s*",
            r"^(?:i\s+(?:want|need|would\s+like)\s+to\s+(?:know|check|understand)\s+(?:about)?)\s*",
        ]
        cleaned = text
        for pat in prefixes:
            cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE).strip()

        cleaned = re.sub(r"^[^\w]+", "", cleaned)
        cleaned = re.sub(r"[?!.,;:\"']+$", "", cleaned).strip()

        if not cleaned:
            cleaned = text[:36].strip()

        words = cleaned.split()
        if len(words) > 6:
            cleaned = " ".join(words[:6])

        words = cleaned.split()
        minor_words = {"a", "an", "the", "and", "but", "or", "for", "nor", "on", "at", "to", "by", "in", "of"}
        titled_words = []
        for i, w in enumerate(words):
            if i == 0 or w.lower() not in minor_words or i == len(words) - 1:
                titled_words.append(w.capitalize() if not w.isupper() else w)
            else:
                titled_words.append(w.lower())
        title = " ".join(titled_words)

        if len(title) > 48:
            title = title[:45].rstrip() + "..."

        return title or fallback

    async def list_sessions(
        self,
        organization_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        workspace_id: str | None = None,
        limit: int = 50,
        visible_workspaces: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        sessions = await self.repo.list_sessions(organization_id, user_id, workspace_id, limit, visible_workspaces)
        results = []
        for session in sessions:
            item = session.to_dict()
            if not session.workspace_id or session.workspace_id == "all":
                item["title"] = "Workspace conversation"
            results.append(item)
        return results

    async def get_session(self, session_id: uuid.UUID) -> dict[str, Any] | None:
        s = await self.repo.get_session(session_id)
        if not s:
            return None
        res = s.to_dict()
        res["messages"] = [m.to_dict() for m in (s.messages or [])]
        return res

    async def create_session(
        self,
        organization_id: uuid.UUID,
        user_id: uuid.UUID | None,
        user_name: str,
        user_role: str,
        title: str = "New Conversation",
        workspace_id: str | None = "all",
        domain: str | None = "global",
    ) -> dict[str, Any]:
        s = await self.repo.create_session(
            organization_id=organization_id,
            user_id=user_id,
            user_name=user_name,
            user_role=user_role,
            title=title,
            workspace_id=workspace_id or "all",
            domain=domain or "global",
        )
        await self.session.commit()
        return s.to_dict()

    async def update_session_title(self, session_id: uuid.UUID, title: str) -> dict[str, Any] | None:
        session_obj = await self.repo.update_session_title(session_id, title)
        if not session_obj:
            return None
        await self.session.commit()
        return session_obj.to_dict()

    async def delete_session(self, session_id: uuid.UUID) -> bool:
        success = await self.repo.delete_session(session_id)
        await self.session.commit()
        return success

    async def process_user_message(
        self,
        session_id: uuid.UUID,
        organization_id: uuid.UUID,
        content: str,
        user_id: uuid.UUID | None = None,
        user_name: str = "User",
        user_role: str = "developer",
        workspace_id: str | None = None,
        domain: str | None = None,
        requested_depth: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        # 1. Fetch existing session & conversation history
        session_obj = await self.repo.get_session(session_id)
        recent_history: list[dict[str, str]] = []
        if session_obj and session_obj.messages:
            org_obj = await self.session.get(Organization, session_obj.organization_id)
            visible_ws = set(
                visible_workspaces(org_obj.governance_config if org_obj else None, session_obj.user_id)
            )
            for m in session_obj.messages[-6:]:
                # Prior answers may contain citations from a now-revoked workspace.
                # Rewrite using user questions only (still within visible workspaces) and retrieve fresh authorized evidence.
                msg_ws = (m.metadata_json or {}).get("workspace_id")
                if not msg_ws or msg_ws not in visible_ws or session_obj.workspace_id not in ("all", msg_ws):
                    continue
                if m.role == "user" and m.content:
                    recent_history.append({"role": m.role, "content": m.content})

        # 2. Store new user message in DB
        user_msg = await self.repo.add_message(
            session_id=session_id,
            role="user",
            content=content,
            metadata_json={"author": user_name, "role": user_role, "workspace_id": workspace_id, "domain": domain},
        )

        effective_domain = domain or (session_obj.domain if session_obj else None) or "global"
        effective_workspace = workspace_id or (session_obj.workspace_id if session_obj else None) or "all"

        # 3. Detect operational mode (Mode A: Document Q&A vs Mode B: Action Evaluation)
        q_lower = content.lower().strip()

        # Questions asking for policy terms, explanations, or definitions are strictly Document Q&A
        is_explicit_document_inquiry = q_lower.startswith((
            "what is ", "what are ", "what does ", "what must ", "what can ", "how long ", "what notice ",
            "does this ", "explain ", "describe ", "which ", "who ",
            "in which ", "under which ", "for which ", "to which ", "where ", "when ", "how ",
        )) or bool(
            re.search(r"\bunder\s+the\s+(?:dpa|agreement|policy|sspa|mca)\b", q_lower)
        ) or bool(
            re.search(r"\b(?:money\s+back|refund\s+window|return\s+window|eligible\s+for\s+a\s+refund|cancel\s+my\s+subscription)\b", q_lower)
        )

        is_action_eval = False
        if not is_explicit_document_inquiry:
            action_eval_patterns = [
                r"\bcan\s+(?:i|we|the\s+agent|an\s+agent|a\s+user|support|tier\s*2)\b",
                r"\bmay\s+(?:i|we|the\s+agent|an\s+agent|a\s+user|support)\b",
                r"\b(?:is|are)\s+(?:the\s+agent|an\s+agent|users?)\s+allowed\s+to\b",
                r"\bam\s+i\s+allowed\s+to\b",
                r"\b(?:approve|issue\s+refund|grant\s+access|override|open\s+port|bypass|execute|wire\s+transfer)\b",
            ]
            has_action_actor = any(re.search(p, q_lower) for p in action_eval_patterns)
            has_action_verb = bool(re.search(r"\b(?:can|may|allowed|approve|authoriz\w*|issue|wire|disburse|bypass)\b", q_lower))
            has_action_target = bool(re.search(r"\b(?:refund|credit|firewall|port\s*22|bypass|wire\s*transfer|wire|payment|disbursement|sign-off)\b", q_lower))
            is_action_eval = has_action_actor or (has_action_verb and has_action_target)

        mode = "action_evaluation" if is_action_eval else "document_qa"

        # 4. Pre-retrieval Conversational Responder (greetings, thanks, goodbye, identity, capabilities, ack)
        from app.services.conversational_responder import ConversationalResponder
        conv_reply = ConversationalResponder.match(content)
        if conv_reply is not None:
            assistant_meta = {
                "mode": "conversational",
                "workspace_id": effective_workspace,
                "answer_status": "CONVERSATIONAL",
                "contract_status": "CONVERSATIONAL",
                "decision": "CONVERSATIONAL",
                "confidence": 1.0,
                "citations": [],
                "warnings": [],
                "has_conflicts": False,
                "conflicts": [],
                "total_evaluated_claims": 0,
                "structured_answer": {
                    "schema_version": "2",
                    "status": "CONVERSATIONAL",
                    "verification_status": "CONVERSATIONAL",
                    "direct_answer": conv_reply.message,
                    "bottom_line_answer": conv_reply.message,
                    "explanation": None,
                    "input_type": conv_reply.intent_type,
                    "detected_topics": [],
                    "suggested_questions": conv_reply.suggested_follow_ups,
                    "suggested_follow_ups": conv_reply.suggested_follow_ups,
                    "verified_claims_used": [],
                    "conditions": [],
                    "exceptions": [],
                    "consequences": [],
                },
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
            assistant_msg = await self.repo.add_message(
                session_id=session_id,
                role="assistant",
                content=conv_reply.message,
                metadata_json=assistant_meta,
            )
            await self.session.commit()
            return {
                "session_id": str(session_id),
                "session_title": session_obj.title if session_obj and effective_workspace != "all" else "New Conversation",
                "user_message": user_msg.to_dict(),
                "assistant_message": assistant_msg.to_dict(),
            }

        # 4b. Input understanding & conversational query normalization
        from app.services.input_understanding import InputUnderstandingService
        input_analysis = InputUnderstandingService.analyze(content, history=recent_history)

        # Phase 1.8: Short-circuit greetings before embedding, retrieval, synthesis, or verification
        if input_analysis.input_type == "greeting":
            greeting_reply = input_analysis.clarification_question or "Hello! How can I help you check your organization's verified policies today?"
            assistant_meta = {
                "mode": "conversational",
                "workspace_id": effective_workspace,
                "answer_status": "CLARIFICATION_NEEDED",
                "contract_status": "CLARIFICATION_NEEDED",
                "decision": "CLARIFY",
                "confidence": 0.0,
                "citations": [],
                "warnings": [],
                "has_conflicts": False,
                "conflicts": [],
                "total_evaluated_claims": 0,
                "structured_answer": {
                    "schema_version": "2",
                    "status": "CLARIFICATION_NEEDED",
                    "verification_status": "CLARIFICATION_NEEDED",
                    "bottom_line_answer": greeting_reply,
                    "input_type": "greeting",
                    "detected_topics": [],
                    "clarification_question": greeting_reply,
                    "suggested_questions": input_analysis.suggested_questions,
                    "verified_claims_used": [],
                    "conditions": [],
                    "exceptions": [],
                },
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
            assistant_msg = await self.repo.add_message(
                session_id=session_id,
                role="assistant",
                content=greeting_reply,
                metadata_json=assistant_meta,
            )
            await self.session.commit()
            return assistant_msg

        t_rw0 = time.perf_counter()
        timeout_stage: str | None = None
        if str(getattr(settings, "enable_query_rewrite", "auto")).lower() == "false" or not recent_history:
            resolved_query = input_analysis.retrieval_query or content.strip()
        else:
            base_query = input_analysis.retrieval_query or content.strip()
            try:
                resolved_query = await asyncio.wait_for(
                    self.resolver.resolve_query(base_query, recent_history),
                    timeout=5.0,
                )
            except Exception:
                timeout_stage = "query_rewrite"
                resolved_query = base_query
        query_rewrite_ms = round((time.perf_counter() - t_rw0) * 1000, 2)

        t_ret0 = time.perf_counter()
        retrieval_engine = ContextRetrievalEngine(self.session, self.llm)
        default_agent_id = uuid.UUID("88888888-8888-8888-8888-888888888888")
        is_high_depth_query = bool(
            re.search(
                r"\b(?:billing|refund|invoice|date|window|prorated|support|re-?imag|disclos|non-disclosure|role|verify|compliance)\b",
                q_lower,
            )
        )
        context_req = ContextQueryRequest(
            organization_id=organization_id,
            agent_id=default_agent_id,
            query=resolved_query,
            user_id=user_id,
            min_trust_score=decimal.Decimal("0.50"),
            max_results=16 if is_high_depth_query else 12,
            domain=effective_domain,
            workspace_id=effective_workspace,
            require_user_scope=True,
        )
        context_res = await retrieval_engine.query_context(context_req)
        retrieval_ms = round((time.perf_counter() - t_ret0) * 1000, 2)

        rel_meta = getattr(context_res, "relevance_metadata", None) or {}
        if rel_meta.get("retrieval_degraded") and rel_meta.get("embedding_source") in ("hash_fallback", "unavailable"):
            degraded_msg = (
                "Embedding provider is currently unavailable after retry. "
                "No unsupported policy determination was made from degraded fallback retrieval."
            )
            assistant_meta = {
                "mode": mode,
                "answer_status": "EMBEDDING_PROVIDER_UNAVAILABLE",
                "contract_status": "EMBEDDING_PROVIDER_UNAVAILABLE",
                "decision": "EMBEDDING_PROVIDER_UNAVAILABLE",
                "confidence": 0.0,
                "citations": [],
                "warnings": [f"embedding_source={rel_meta.get('embedding_source')}"],
                "has_conflicts": False,
                "conflicts": [],
                "total_evaluated_claims": 0,
                "relevance": rel_meta,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
            assistant_msg = await self.repo.add_message(
                session_id=session_id,
                role="assistant",
                content=degraded_msg,
                metadata_json=assistant_meta,
            )
            await self.session.commit()
            return {
                "session_id": str(session_id),
                "session_title": session_obj.title if session_obj and effective_workspace != "all" else "New Conversation",
                "user_message": user_msg.to_dict(),
                "assistant_message": assistant_msg.to_dict(),
            }

        # 5. Extract retrieved context, conflicts, and trust scores
        included_claims = context_res.context
        has_conflicts = len(context_res.conflicts) > 0

        avg_trust = (
            sum(float(item.trust_score) for item in included_claims) / len(included_claims)
            if included_claims else 0.50
        )

        # 6. Formulate citations with full provenance (deduplicating identical claim statements)
        retrieved_claim_ids = [str(item.claim_id) for item in included_claims if getattr(item, "claim_id", None)]
        citations = []
        seen_claims = set()
        for idx, item in enumerate(included_claims):
            norm_text = item.claim.strip().lower()
            if norm_text in seen_claims:
                continue
            seen_claims.add(norm_text)
            citations.append({
                "source_index": len(citations) + 1,
                "claim_id": item.claim_id,
                "document_id": item.document_id,
                "folder_name": getattr(item.source, "folder_name", None) or (item.governed_package.folder_name if item.governed_package else None) or "Enterprise Policies",
                "folder_id": getattr(item.source, "folder_id", None) or (item.governed_package.folder_id if item.governed_package else None),
                "evidence_lane": getattr(item, "evidence_lane", "canonical"),
                "claim_text": item.claim,
                "trust_score": float(item.trust_score),
                "retrieval_score": float(getattr(item, "retrieval_score", 0.0)),
                "semantic_score": float(getattr(item, "semantic_score", 0.0)),
                "lexical_score": float(getattr(item, "lexical_score", 0.0)),
                "retrieval_rank": idx + 1,
                "source_title": item.source.document if item.source else "Knowledge Base",
                "section": item.source.section if item.source else None,
                "page": item.source.page if item.source else None,
                "validity": item.validity.status if item.validity else "active",
                "evidence": item.evidence,
                "subject": item.governed_package.actor if item.governed_package else getattr(item, "subject", None),
                "predicate": getattr(item, "predicate", None),
                "object": item.governed_package.recipient if item.governed_package else getattr(item, "object", item.claim),
                "modality": item.governed_package.modality if item.governed_package else "UNSPECIFIED",
                "certification_tier": getattr(item.governed_package, "certification_provenance", "AUTOMATED_CERTIFIED"),
                "section_context": [
                    sc.model_dump() if hasattr(sc, "model_dump") else sc
                    for sc in getattr(item, "section_context", [])
                ],
            })

        warnings = []
        if has_conflicts:
            for conf in context_res.conflicts:
                desc = conf.get("description") or "Contradictory evidence detected between active sources."
                warnings.append(f"Disputed evidence: {desc}")

        # 7. Execute according to Mode
        audit_id = None
        risk_level = None
        answer_status = None

        if mode == "action_evaluation":
            # Mode B: Evaluate Proposed Action via DecisionEvaluator
            decision_contexts = [
                DecisionContextItem(
                    claim=item.claim,
                    source=item.source.document if item.source else "Knowledge Base",
                    authority_level=int(float(item.trust_score) * 100),
                    scope=effective_domain,
                )
                for item in included_claims
            ]
            evaluator = DecisionEvaluator(llm_provider=self.llm, session=self.session)
            eval_req = DecisionEvaluateRequest(
                decision=content,
                actor=DecisionActor(id=str(user_id or "user-default"), role=user_role),
                context=decision_contexts,
                organization_id=organization_id,
            )
            try:
                eval_res = await asyncio.wait_for(
                    evaluator.evaluate(eval_req, session=self.session),
                    timeout=12.0,
                )
            except asyncio.TimeoutError:
                timeout_stage = "decision_evaluator"
                eval_res = type(
                    "_TimeoutEval",
                    (),
                    {
                        "decision": "REVIEW",
                        "risk": "MEDIUM",
                        "audit_id": f"timeout_{uuid.uuid4().hex[:8]}",
                        "reasons": ["Decision evaluation timed out after 12s; escalated for human review."],
                        "suggested_action": "Review the applicable policy manually before proceeding.",
                    },
                )()

            decision = eval_res.decision  # ALLOW, BLOCK, REVIEW, CLARIFY
            risk_level = eval_res.risk    # LOW, MEDIUM, HIGH
            audit_id = eval_res.audit_id
            confidence = round(avg_trust, 2)
            if decision in ("ALLOW", "BLOCK"):
                answer_status = "ANSWERED"
            elif decision == "CLARIFY":
                answer_status = "CLARIFICATION_NEEDED"
            else:
                answer_status = "PARTIAL"

            plain_reason = eval_res.reasons[0] if eval_res.reasons else "Evaluated against authorized enterprise policies."
            req_conds = [
                r for r in eval_res.reasons
                if any(k in r.lower() for k in ("missing", "not authorized", "insufficient", "approval", "required", "blocked", "role", "condition", "unless", "if "))
            ]
            evidence_rules = [
                {
                    "source_index": c["source_index"],
                    "source_title": c["source_title"],
                    "section": c.get("section"),
                    "claim_text": c["claim_text"],
                    "trust_score": c["trust_score"],
                }
                for c in citations[:5]
            ]
            action_eval_data = {
                "verdict": decision,
                "reason": plain_reason,
                "plain_language_reason": plain_reason,
                "matched_claims": [c.claim for c in decision_contexts],
                "evidence_backed_rules": evidence_rules,
                "required_conditions": req_conds,
                "missing_requirements": req_conds,
                "audit_id": audit_id,
                "suggested_action": eval_res.suggested_action,
                "suggested_next_action": eval_res.suggested_action,
                "risk_level": risk_level,
            }

            # Format authoritative decision report (preserve grounded operative claims)
            bullet_reasons = "\n".join(f"- {r}" for r in eval_res.reasons) if eval_res.reasons else "- Evaluated against enterprise baseline policies."
            next_action_str = f"\n\n**Recommended Next Action:** {eval_res.suggested_action}" if eval_res.suggested_action else ""
            claim_evidence_lines = "\n".join(
                f"• **[Source {c['source_index']}]** {c['claim_text']}"
                for c in citations[:5]
            )
            evidence_section = f"\n\n### 📜 Verified Operative Claims\n{claim_evidence_lines}" if claim_evidence_lines else ""
            synthesized_answer = (
                f"### 🛡️ Decision Governance Verdict: **{decision}**\n\n"
                f"**Evaluated Action:** {content}\n\n"
                f"**Policy Findings & Entitlements:**\n{bullet_reasons}"
                f"{next_action_str}{evidence_section}\n\n"
                f"🔒 **Governance Audit ID:** `{audit_id}` • **Risk Assessment:** {risk_level}"
            )
        else:
            # Mode A: Document Q&A Synthesis with typed PolicyAnswerContract
            from app.services.policy_answer_synthesizer import PolicyAnswerSynthesizer
            from app.services.policy_wording_refiner import PolicyWordingRefiner

            t_syn0 = time.perf_counter()
            structured_contract = PolicyAnswerSynthesizer.synthesize_structured(
                query=resolved_query,
                citations=citations,
                has_conflicts=has_conflicts,
                conflicts_data=context_res.conflicts,
                warnings=warnings,
                history=recent_history,
                workspace=effective_workspace,
                requested_depth=requested_depth,
                mode=mode,
                retrieval_relevance=getattr(context_res, "relevance_metadata", None),
                input_analysis=input_analysis,
            )
            synthesis_ms = round((time.perf_counter() - t_syn0) * 1000, 2)

            t_ref0 = time.perf_counter()
            structured_contract, synthesized_answer = await PolicyWordingRefiner.refine_contract(
                contract=structured_contract,
                citations=citations,
                has_conflicts=has_conflicts,
                llm_provider=self.llm,
            )
            wording_refiner_ms = round((time.perf_counter() - t_ref0) * 1000, 2)
            if (structured_contract.wording_metadata or {}).get("fallback_reason") == "timeout_or_error":
                timeout_stage = timeout_stage or "wording_refiner"
            answer_status = structured_contract.verification_status

            if structured_contract.status in ("ABSTAINED", "CLARIFICATION_NEEDED") or answer_status in ("NO_VERIFIED_RULE", "CLARIFICATION_NEEDED"):
                decision = "CLARIFY"
                confidence = 0.0
                citations = []
            elif answer_status == "DISPUTED":
                decision = "REVIEW"
                confidence = round(avg_trust * 0.85, 2)
            elif structured_contract.status == "PARTIAL" or answer_status == "PARTIALLY_GROUNDED":
                decision = "REVIEW"
                confidence = round(min(0.75, avg_trust), 2)
            elif answer_status == "VERIFIED":
                decision = "ANSWERED"
                confidence = round(float(structured_contract.grounding_score or avg_trust), 2)
            else:
                decision = "REVIEW"
                confidence = round(avg_trust, 2)

            if citations and not has_conflicts:
                used_ids = {c.claim_id for c in (structured_contract.verified_claims_used or []) if getattr(c, "claim_id", None)}
                if used_ids:
                    filtered_cits = [c for c in citations if c.get("claim_id") in used_ids]
                    if filtered_cits:
                        old_to_new: dict[int, int] = {}
                        for new_idx, c in enumerate(filtered_cits, 1):
                            old_idx = int(c.get("source_index") or new_idx)
                            old_to_new[old_idx] = new_idx
                            c["source_index"] = new_idx
                        for vc in (structured_contract.verified_claims_used or []):
                            if getattr(vc, "source_index", None) in old_to_new:
                                vc.source_index = old_to_new[vc.source_index]
                        if old_to_new:
                            def _renum(text_val: str) -> str:
                                return re.sub(
                                    r"\[Source\s+(\d+)\]",
                                    lambda m: f"[Source {old_to_new.get(int(m.group(1)), int(m.group(1)))}]",
                                    text_val,
                                )

                            synthesized_answer = _renum(synthesized_answer)
                            structured_contract.bottom_line_answer = _renum(structured_contract.bottom_line_answer)
                            for blk in (structured_contract.explanation_blocks or []):
                                for st in (blk.statements or []):
                                    st.text = _renum(st.text)
                                    if getattr(st, "source_indices", None):
                                        st.source_indices = [old_to_new.get(idx, idx) for idx in st.source_indices]
                                    if getattr(st, "citations", None):
                                        st.citations = [_renum(ct) for ct in st.citations]
                        citations = filtered_cits

            try:
                from app.services.quality_monitor import QualityMonitorService
                QualityMonitorService.record_chat_outcome(
                    organization_id=str(organization_id),
                    workspace_id=str(effective_workspace),
                    status=structured_contract.status,
                    decision=decision,
                    latency_ms=0.0,
                    citations=citations,
                    relevance_meta=getattr(context_res, "relevance_metadata", None),
                )
            except Exception:
                pass

        # 7. Verify synthesized answer against retrieved citations and numerical assertions.
        # Abstention status must come strictly from server-controlled evidence evaluation
        # (never from natural-language phrases in LLM output).
        t_ver0 = time.perf_counter()
        is_server_abstention = (
            mode == "document_qa"
            and structured_contract is not None
            and structured_contract.status in ("ABSTAINED", "CLARIFICATION_NEEDED")
            and len(structured_contract.verified_claims_used or []) == 0
            and not citations
            and decision == "CLARIFY"
        )
        if is_server_abstention:
            abstention_status = (
                structured_contract.verification_status
                if structured_contract.verification_status in ("NO_VERIFIED_RULE", "CLARIFICATION_NEEDED", "ABSTAINED")
                else "NO_VERIFIED_RULE"
            )
            # Emit only server-controlled synthesizer abstention text (never arbitrary provider text).
            synthesized_answer = (
                structured_contract.bottom_line_answer
                or "No applicable authorized policy found for this request."
            )
            verification_result = AnswerVerifier.build_application_abstention(
                status=abstention_status,
            )
            answer_status = abstention_status
            confidence = 0.0
            citations = []
        else:
            try:
                verification_result = AnswerVerifier.verify(
                    synthesized_answer=synthesized_answer,
                    citations=citations,
                    has_conflicts=has_conflicts,
                    mode=mode,
                    evaluated_action=content if mode == "action_evaluation" else None,
                )
            except Exception as ver_exc:
                logger.warning("AnswerVerifier failed closed: %s", ver_exc)
                from app.services.answer_verifier import AnswerVerificationResult
                verification_result = AnswerVerificationResult(
                    is_verified=False,
                    verification_status="UNVERIFIED",
                    grounding_score=0.0,
                    hallucination_warnings=["Verification service failed; answer withheld."],
                )
        verification_ms = round((time.perf_counter() - t_ver0) * 1000, 2)

        if not verification_result.is_verified and not is_server_abstention:
            synthesized_answer = "I could not verify this answer against the authorized evidence."
            answer_status = "ABSTAINED"
            confidence = 0.0
            decision = "CLARIFY"
            citations = []

        if verification_result.hallucination_warnings:
            for hw in verification_result.hallucination_warnings:
                if hw not in warnings:
                    warnings.append(hw)

        metadata_json = {
            "mode": mode,
            "resolved_query": resolved_query if resolved_query != content else None,
            "answer_status": answer_status,
            "decision": decision,
            "is_abstention": bool(is_server_abstention or not verification_result.is_verified),
            "answer_verified": bool(verification_result.is_verified and not is_server_abstention),
            "mcp_eligible": bool(verification_result.is_verified and not is_server_abstention and len(citations) > 0),
            "risk_level": risk_level,
            "retrieved_claim_ids": retrieved_claim_ids,
            "selected_sources": [c.get("source_title") for c in citations],
            "omitted_retrieved_claims": [cid for cid in retrieved_claim_ids if cid not in {str(c.get("claim_id")) for c in citations}],
            "retrieval_trust_breakdown": [
                {
                    "claim_id": str(c.get("claim_id")),
                    "retrieval_rank": c.get("retrieval_rank"),
                    "retrieval_score": c.get("retrieval_score"),
                    "trust_score": c.get("trust_score"),
                    "source_title": c.get("source_title"),
                }
                for c in citations
            ],
            "stage_timings": {
                "query_rewrite_ms": query_rewrite_ms,
                "retrieval_ms": retrieval_ms,
                "synthesis_ms": locals().get("synthesis_ms", 0.0),
                "wording_refiner_ms": locals().get("wording_refiner_ms", 0.0),
                "verification_ms": verification_ms,
                "total_ms": round((time.perf_counter() - t0) * 1000, 2),
                "timeout_stage": timeout_stage,
            },
            "audit_id": audit_id,
            "confidence": confidence,
            "trust_score": round(avg_trust, 2),
            "citations": citations,
            "warnings": warnings,
            "has_conflicts": has_conflicts,
            "conflicts": context_res.conflicts,
            "total_evaluated_claims": len(context_res.context),
            "verification": verification_result.to_dict(),
            "structured_answer": structured_contract.model_dump() if "structured_contract" in locals() else None,
            "contract_status": structured_contract.status if "structured_contract" in locals() else None,
            "relevance": structured_contract.relevance.model_dump() if ("structured_contract" in locals() and structured_contract.relevance) else getattr(context_res, "relevance_metadata", None),
            "response_plan": structured_contract.response_plan.model_dump() if ("structured_contract" in locals() and structured_contract.response_plan) else None,
            "scope_summary": structured_contract.scope_summary.model_dump() if ("structured_contract" in locals() and structured_contract.scope_summary) else None,
            "action_evaluation": action_eval_data if "action_eval_data" in locals() else None,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "latency_spans": {
                "query_rewrite_ms": query_rewrite_ms,
                "retrieval_ms": retrieval_ms,
                "total_ms": round((time.perf_counter() - t0) * 1000, 2),
                "model": getattr(self.llm, "model", None),
                "embedding_model": getattr(self.llm, "emb_model", None),
            },
            "feature_flags": {
                "enable_adaptive_composition": getattr(settings, "enable_adaptive_composition", True),
                "enable_llm_wording_refinement": getattr(settings, "enable_llm_wording_refinement", False),
            },
            "wording_outcome": structured_contract.wording_metadata if ("structured_contract" in locals() and structured_contract.wording_metadata) else None,
        }
        if not verification_result.is_verified:
            for field in ("structured_answer", "response_plan", "scope_summary",
                          "action_evaluation", "wording_outcome"):
                metadata_json[field] = None
            metadata_json["contract_status"] = "ABSTAINED"

        logger.info(
            "chat_latency_spans org=%s session=%s mode=%s query_rewrite_ms=%.2f retrieval_ms=%.2f total_ms=%.2f",
            organization_id,
            session_id,
            mode,
            query_rewrite_ms,
            retrieval_ms,
            metadata_json["latency_ms"],
        )

        metadata_json["workspace_id"] = effective_workspace

        # 8. Store assistant message in DB
        assistant_msg = await self.repo.add_message(
            session_id=session_id,
            role="assistant",
            content=synthesized_answer,
            metadata_json=metadata_json,
        )

        # 9. Auto-assign smart title if current title is generic or blank
        current_title = (session_obj.title or "").strip() if session_obj else ""
        is_generic_title = (
            not current_title
            or current_title in ("New Conversation", "Untitled Conversation")
            or current_title.endswith("New Conversation")
            or current_title.startswith("[")
        )
        if effective_workspace == "all":
            current_title = "Workspace conversation"
        elif is_generic_title and session_obj:
            smart_title = self.generate_smart_title(content)
            if smart_title and smart_title != "New Conversation":
                session_obj.title = smart_title
                current_title = smart_title

        await self.session.commit()

        return {
            "session_id": str(session_id),
            "session_title": current_title,
            "user_message": user_msg.to_dict(),
            "assistant_message": assistant_msg.to_dict(),
        }
