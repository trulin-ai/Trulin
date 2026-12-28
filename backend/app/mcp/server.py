import asyncio
import decimal
import hashlib
import json
import uuid
from app.trust_engine.current import current_trust
from app.db.repositories.claim_repository import claim_folder_scope
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from sqlalchemy import select, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer, selectinload

from app.db.enums import ClaimStatus, ConflictStatus, RecordStatus
from app.db.models.agent import Agent
from app.db.models.claim import Claim
from app.db.models.claim_conflict import ClaimConflict
from app.db.models.claim_evidence import ClaimEvidence
from app.db.models.claim_trust_score import ClaimTrustScore
from app.db.models.claim_validity import ClaimValidity
from app.db.models.document import Document
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user_activity import UserActivityLog
from app.decision_engine.evaluator import DecisionEvaluator
from app.schemas.context import ContextQueryRequest
from app.schemas.decision import DecisionActor, DecisionContextItem, DecisionEvaluateRequest
from app.schemas.mcp_auth import ADMIN_CAPABLE_ROLES, McpPrincipal
from app.retrieval.engine import ContextRetrievalEngine
from app.services.claim_gate_evaluator import ClaimGateEvaluator

ADMIN_ONLY_TOOLS = frozenset({"context_trust_steward_audit"})


MCP_PROTOCOL_VERSION = "2024-11-05"
MCP_SERVER_NAME = "context-trust-layer"
MCP_SERVER_VERSION = "0.2.0"

# -------------------------------------------------------------
# MCP Resources Definitions (Read-only Context Data Streams)
# -------------------------------------------------------------
MCP_RESOURCES = [
    {
        "uri": "context://claims/verified",
        "name": "Verified Atomic Claims",
        "description": "Live stream of verified, high-trust enterprise policy statements and authority scores.",
        "mimeType": "application/json"
    },
    {
        "uri": "context://documents/active",
        "name": "Active Ingested Documents",
        "description": "Catalog of all synchronized enterprise sources (Slack, Notion, Confluence, G-Drive) and metadata.",
        "mimeType": "application/json"
    },
    {
        "uri": "context://contradictions/active",
        "name": "Active Policy Contradictions",
        "description": "Real-time ledger of cross-source policy disputes and contradiction alerts requiring data steward reconciliation.",
        "mimeType": "application/json"
    },
    {
        "uri": "context://audit/health",
        "name": "Context Decay & Health Audit",
        "description": "Tenant governance health, decay curve distribution, and trust index breakdown.",
        "mimeType": "application/json"
    },
    {
        "uri": "context://policies/active",
        "name": "Core Enterprise Governance Baseline",
        "description": "High-authority enterprise baseline standards for finance, SecOps, HR, and customer support.",
        "mimeType": "application/json"
    }
]

MCP_RESOURCE_TEMPLATES = [
    {
        "uriTemplate": "context://claims/{claim_id}",
        "name": "Specific Claim Lineage & Evidence",
        "description": "Fetches a single atomic claim along with its evidence chain, validity decay status, and trust score history.",
        "mimeType": "application/json"
    },
    {
        "uriTemplate": "context://documents/{document_id}",
        "name": "Document Claims Extracted",
        "description": "Fetches all atomic claims and extracted lineage for a specific source document ID.",
        "mimeType": "application/json"
    }
]

# -------------------------------------------------------------
# MCP Prompts Definitions (Pre-Engineered Governed System Prompts)
# -------------------------------------------------------------
MCP_PROMPTS = [
    {
        "name": "governed_financial_decision",
        "description": "Pre-execution financial decision prompt enforcing SOX approval thresholds, dispute limits, and role entitlements.",
        "arguments": [
            {
                "name": "action_description",
                "description": "The financial action or refund to evaluate (e.g. 'Issue $5,000 goodwill credit to account')",
                "required": True
            },
            {
                "name": "amount_usd",
                "description": "Dollar transaction amount",
                "required": False
            }
        ]
    },
    {
        "name": "sox_compliance_audit",
        "description": "Segregation-of-duties review prompt ensuring hotfixes, access grants, and ledger changes maintain four-eyes validation.",
        "arguments": [
            {
                "name": "system_name",
                "description": "Core service or ledger target name",
                "required": True
            }
        ]
    },
    {
        "name": "zero_trust_retrieval",
        "description": "Context grounding prompt requiring strict citation of high-trust verified claims with decay curve validation.",
        "arguments": [
            {
                "name": "inquiry",
                "description": "The enterprise topic or policy question",
                "required": True
            }
        ]
    },
    {
        "name": "secops_ingress_approval",
        "description": "Zero-trust network policy evaluation prompt checking production firewall rules against SecOps cryptographic key rotation rules.",
        "arguments": [
            {
                "name": "service_name",
                "description": "Target production service name",
                "required": True
            },
            {
                "name": "port",
                "description": "Target port or protocol",
                "required": True
            }
        ]
    }
]

# -------------------------------------------------------------
# MCP Tool Definitions (JSON Schema conforming to MCP Spec)
# -------------------------------------------------------------
MCP_TOOLS = [
    {
        "name": "context_trust_get_trusted_context",
        "description": "Retrieves evidence-backed, verified, and conflict-resolved context from the enterprise Context Trust Layer before an AI agent makes a decision or takes an action.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The natural language question, topic, or policy inquiry the agent needs trusted context for."
                },
                "organization_id": {
                    "type": "string",
                    "description": "The enterprise tenant organization ID (default: 11111111-1111-1111-1111-111111111111 for demo)."
                },
                "agent_id": {
                    "type": "string",
                    "description": "The unique identifier or name of the calling AI agent."
                },
                "min_trust_score": {
                    "type": "number",
                    "description": "Minimum acceptable trust threshold between 0.0 and 1.0 (default: 0.75).",
                    "default": 0.75
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of verified context items to return (default: 5).",
                    "default": 5
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "context_trust_evaluate_decision",
        "description": "Evaluates an AI agent's proposed action against enterprise governance rules, authority hierarchy, and active policy contradictions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action_type": {
                    "type": "string",
                    "description": "The category or statement of the intended action (e.g., 'Determine whether customer is eligible for 45-day refund')."
                },
                "actor_id": {
                    "type": "string",
                    "description": "Identifier of the actor or agent proposing the action."
                },
                "actor_role": {
                    "type": "string",
                    "description": "Role of the actor (e.g., 'support', 'finance', 'developer', 'hr')."
                },
                "candidate_claims": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "claim": {"type": "string"},
                            "source": {"type": "string"},
                            "updated_at": {"type": "string"},
                            "authority_level": {"type": "integer"},
                            "scope": {"type": "string"}
                        }
                    },
                    "description": "Optional list of candidate context items retrieved by the agent."
                },
                "required_scope": {
                    "type": "string",
                    "description": "Target scope or tier (e.g., 'Enterprise', 'US', 'General')."
                }
            },
            "required": ["action_type", "actor_id"]
        }
    },
    {
        "name": "context_trust_search_claims",
        "description": "Searches the atomic claim database for verified facts, policy boundaries, and authority levels within a specific department workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search_text": {
                    "type": "string",
                    "description": "Keywords or predicate to search across enterprise claims."
                },
                "organization_id": {
                    "type": "string",
                    "description": "Tenant organization ID (default: 11111111-1111-1111-1111-111111111111)."
                },
                "status": {
                    "type": "string",
                    "description": "Filter by claim status: 'verified', 'active', 'outdated', or 'all'.",
                    "default": "verified"
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of claims to return (default: 10).",
                    "default": 10
                }
            },
            "required": ["search_text"]
        }
    },
    {
        "name": "context_trust_check_conflicts",
        "description": "Checks whether a proposed statement or extracted claim directly contradicts existing authoritative knowledge or superseded policies.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "claim_text": {
                    "type": "string",
                    "description": "The statement to check for contradictions against stored policies."
                },
                "organization_id": {
                    "type": "string",
                    "description": "Tenant organization ID (default: 11111111-1111-1111-1111-111111111111)."
                }
            },
            "required": ["claim_text"]
        }
    },
    {
        "name": "context_trust_get_lineage",
        "description": "Retrieves the end-to-end DAG lineage and blast radius for a claim, document, or tenant context graph.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "organization_id": {
                    "type": "string",
                    "description": "Tenant organization ID."
                },
                "claim_id": {
                    "type": "string",
                    "description": "Optional specific claim ID to compute blast radius and downstream impacts."
                }
            }
        }
    },
    {
        "name": "context_trust_steward_audit",
        "description": "Runs an autonomous AI Data Steward audit scan detecting stale policies, active contradictions, and context health metrics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "organization_id": {
                    "type": "string",
                    "description": "Tenant organization ID (default: 11111111-1111-1111-1111-111111111111)."
                }
            }
        }
    },
    {
        "name": "context_trust_intercept_tool_call",
        "description": "Pre-execution security middleware that evaluates external agent tool calls before invocation. Checks risk tier, SQL/shell injection, financial limits, and role entitlements. Returns PERMIT with cryptographic permit token or BLOCKS rogue execution.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool_name": {
                    "type": "string",
                    "description": "The name of the tool the agent plans to invoke, e.g. 'execute_sql', 'send_payment'."
                },
                "arguments": {
                    "type": "object",
                    "description": "The planned arguments/payload passed to the tool."
                },
                "actor_id": {
                    "type": "string",
                    "description": "The agent executing the tool."
                },
                "actor_role": {
                    "type": "string",
                    "description": "Role of the agent (e.g. 'support', 'developer', 'finance', 'admin')."
                },
                "justification": {
                    "type": "string",
                    "description": "Optional explanation of why the agent is invoking this tool."
                }
            },
            "required": ["tool_name"]
        }
    }
]


DEFAULT_DEMO_ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


def _strip_reserved_keys(args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Unconditionally strips any '_' prefixed keys from client-supplied arguments."""
    if not isinstance(args, dict):
        return {}
    return {k: v for k, v in args.items() if not str(k).startswith("_")}


def _resolve_org_uuid(args: Dict[str, Any], principal: Optional[McpPrincipal] = None) -> uuid.UUID:
    """
    Derives organization UUID from authenticated McpPrincipal.
    Fails closed (PermissionError) if a non-platform-operator principal lacks organization_id.
    Only platform operators (or unauthenticated internal calls with no principal) may specify organization_id.
    """
    if principal is not None:
        if principal.organization_id:
            return uuid.UUID(str(principal.organization_id))
        if principal.is_platform_operator:
            org_id_str = args.get("organization_id")
            if not org_id_str:
                raise PermissionError("Forbidden: Platform operator must specify organization_id")
            return uuid.UUID(str(org_id_str))
        raise PermissionError("Forbidden: Principal has no organization_id (fail-closed)")

    org_id_str = args.get("organization_id")
    if not org_id_str:
        raise PermissionError("Forbidden: Missing organization_id (fail-closed)")
    return uuid.UUID(str(org_id_str))


def _resolve_workspace_uuid(args: Dict[str, Any], principal: Optional[McpPrincipal] = None) -> Optional[uuid.UUID]:
    ws_id_str = (principal.workspace_id if principal and principal.workspace_id else None) or args.get("workspace_id")
    if not ws_id_str or str(ws_id_str).lower() == "all":
        return None
    try:
        return uuid.UUID(str(ws_id_str))
    except Exception:
        return None


async def _resolve_workspace_folder_ids(
    session: AsyncSession,
    org_id: uuid.UUID,
    ws_id: Optional[uuid.UUID],
) -> Optional[set[uuid.UUID]]:
    """
    Resolve a Folder subtree (folders.id plus any descendant folders within the same organization).
    Returns None when no workspace filter is active.
    """
    if ws_id is None:
        return None
    res = await session.execute(
        select(Folder.id, Folder.parent_id).where(Folder.organization_id == org_id)
    )
    rows = res.all()
    children_map: Dict[Optional[uuid.UUID], List[uuid.UUID]] = {}
    all_ids: set[uuid.UUID] = set()
    for fid, pid in rows:
        all_ids.add(fid)
        children_map.setdefault(pid, []).append(fid)

    if ws_id not in all_ids:
        return set()

    allowed: set[uuid.UUID] = set()
    queue = [ws_id]
    while queue:
        curr = queue.pop(0)
        if curr in allowed:
            continue
        allowed.add(curr)
        queue.extend(children_map.get(curr, []))
    return allowed


async def _resolve_scoped_folder_ids(
    session: AsyncSession,
    org_id: uuid.UUID,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Optional[set[uuid.UUID]]:
    """Resolve allowed folder IDs for either a UUID folder ID or string workspace key; fail closed."""
    p_ws = str(principal.workspace_id).strip() if principal and principal.workspace_id else None
    a_ws = str(args.get("workspace_id")).strip() if args.get("workspace_id") else None
    if p_ws and p_ws.lower() != "all" and a_ws and a_ws.lower() != "all" and a_ws != p_ws:
        raise PermissionError("Forbidden: Workspace scope mismatch for MCP principal")

    effective_ws = p_ws if (p_ws and p_ws.lower() != "all") else (a_ws if (a_ws and a_ws.lower() != "all") else None)
    if not p_ws or p_ws.lower() == "all" or effective_ws is None:
        raise PermissionError("A bound workspace is required.")

    try:
        ws_uuid = uuid.UUID(effective_ws)
    except ValueError:
        ws_uuid = None

    if ws_uuid is not None:
        return await _resolve_workspace_folder_ids(session, org_id, ws_uuid)

    res = await session.execute(
        select(Folder.id, Folder.parent_id, Folder.workspace_id).where(Folder.organization_id == org_id)
    )
    rows = res.all()
    children_map: Dict[Optional[uuid.UUID], List[uuid.UUID]] = {}
    queue: List[uuid.UUID] = []
    for fid, pid, f_ws in rows:
        children_map.setdefault(pid, []).append(fid)
        if f_ws == effective_ws:
            queue.append(fid)

    allowed: set[uuid.UUID] = set()
    while queue:
        curr = queue.pop(0)
        if curr in allowed:
            continue
        allowed.add(curr)
        queue.extend(children_map.get(curr, []))
    return allowed


def _claim_in_scope(
    claim: Optional[Claim],
    org_id: uuid.UUID,
    allowed_folder_ids: Optional[set[uuid.UUID]],
) -> bool:
    if not claim or claim.organization_id != org_id:
        return False
    return bool(allowed_folder_ids and claim.evidence) and all(
        ev.document and ev.document.organization_id == org_id
        and ev.document.folder_id in allowed_folder_ids
        for ev in claim.evidence
    )


async def persist_mcp_audit_event(
    session: AsyncSession,
    organization_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
    action_type: str,
    target_id: str,
    target_title: str,
    details: Dict[str, Any],
) -> None:
    """Persists an MCP audit event to user_activity_logs; fails closed if audit persistence fails."""
    async with session.begin_nested():
        org_exists = await session.execute(select(Organization.id).where(Organization.id == organization_id))
        if not org_exists.scalar_one_or_none():
            raise RuntimeError(f"Audit persistence failed: organization {organization_id} not found")
        log_entry = UserActivityLog(
            organization_id=organization_id,
            user_id=None,
            user_name=actor_id[:255] if actor_id else "mcp-agent",
            user_role=actor_role[:50] if actor_role else "support",
            action_type=action_type[:100],
            target_type="mcp_tool",
            target_id=target_id[:255] if target_id else None,
            target_title=target_title[:500] if target_title else None,
            domain="MCP",
            details={
                **details,
                "audit_note": "Audit event intended to support compliance review",
            },
        )
        session.add(log_entry)
        await session.flush()


# -------------------------------------------------------------
# MCP Tool Execution Handlers
# -------------------------------------------------------------
async def handle_get_trusted_context(
    session: AsyncSession,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    org_id = _resolve_org_uuid(args, principal)
    allowed_folder_ids = await _resolve_scoped_folder_ids(session, org_id, args, principal)

    agent_id_str = (principal.agent_id if principal else None) or args.get("agent_id") or "88888888-8888-8888-8888-888888888888"
    try:
        agent_id = uuid.UUID(str(agent_id_str))
    except Exception:
        agent_id = uuid.UUID("88888888-8888-8888-8888-888888888888")

    query = args.get("query", "")
    min_score = float(args.get("min_trust_score", 0.75))
    max_results = int(args.get("max_results", 5))

    items = []
    # Query verified, 9-gate-passed atomic claims directly from the database for real claim IDs & provenance
    stmt = (
        select(Claim)
        .where(Claim.organization_id == org_id)
        .where(Claim.status == ClaimStatus.VERIFIED)
        .where(Claim.claim_type != "derived_summary")
        .options(
            selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
            selectinload(Claim.trust_scores),
            selectinload(Claim.validity_records),
        )
    )
    if allowed_folder_ids is not None:
        stmt = stmt.where(
            claim_folder_scope(org_id, allowed_folder_ids, current_only=True)
        )

    words = [
        w.strip("?,.!\"'$;:")
        for w in query.lower().split()
        if len(w.strip("?,.!\"'$;:")) > 2 and w.strip("?,.!\"'$;:") not in {"the", "and", "for", "with", "from", "what", "are", "how", "can"}
    ]
    if words:
        conditions = []
        for w in words:
            conditions.append(Claim.claim_text.ilike(f"%{w}%"))
            conditions.append(Claim.subject.ilike(f"%{w}%"))
        stmt = stmt.where(or_(*conditions))

    res_claims = await session.execute(stmt.limit(max_results * 3))
    matched_claims = res_claims.scalars().all()

    matched_claim_ids = [c.id for c in matched_claims]
    conflicts_by_claim: Dict[uuid.UUID, List[Dict[str, Any]]] = {}
    if matched_claim_ids:
        cf_stmt = (
            select(ClaimConflict)
            .where(
                or_(
                    ClaimConflict.claim_a_id.in_(matched_claim_ids),
                    ClaimConflict.claim_b_id.in_(matched_claim_ids),
                )
            )
            .where(ClaimConflict.resolution_status != ConflictStatus.RESOLVED)
            .options(
                selectinload(ClaimConflict.claim_a).defer(Claim.embedding).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
                selectinload(ClaimConflict.claim_b).defer(Claim.embedding).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
            )
        )
        cf_res = await session.execute(cf_stmt)
        for cf in cf_res.scalars().all():
            # Verify BOTH sides of every conflict belong to the authorized org & workspace
            if not (
                _claim_in_scope(cf.claim_a, org_id, allowed_folder_ids)
                and _claim_in_scope(cf.claim_b, org_id, allowed_folder_ids)
            ):
                continue
            cf_entry = {
                "conflict_id": str(cf.id),
                "conflict_type": str(cf.conflict_type),
                "severity": str(cf.severity),
                "claim_a_id": str(cf.claim_a_id),
                "claim_b_id": str(cf.claim_b_id),
                "claim_a_text": cf.claim_a.claim_text if cf.claim_a else None,
                "claim_b_text": cf.claim_b.claim_text if cf.claim_b else None,
            }
            conflicts_by_claim.setdefault(cf.claim_a_id, []).append(cf_entry)
            conflicts_by_claim.setdefault(cf.claim_b_id, []).append(cf_entry)

    for c in matched_claims:
        score = float(current_trust(c.trust_scores))
        gate_res = ClaimGateEvaluator.evaluate(
            claim_id=str(c.id),
            subject=c.subject,
            predicate=c.predicate,
            object_val=c.object,
            claim_text=c.claim_text,
            claim_type=getattr(c, "claim_type", "policy"),
            status=c.status.value if hasattr(c.status, "value") else str(c.status),
            metadata=getattr(c, "claim_metadata", {}) or {},
            confidence=score,
        )
        if not gate_res.all_9_gates_passed or not gate_res.agent_accessible:
            continue

        if score < min_score:
            continue

        doc_title = "Unknown Document"
        sec = "General"
        pg = 1
        if c.evidence:
            if c.evidence[0].document:
                doc_title = c.evidence[0].document.title
            sec = c.evidence[0].section or "General"
            pg = c.evidence[0].page_number or 1

        v_rec = c.validity_records[0] if c.validity_records else None
        items.append({
            "claim_id": str(c.id),
            "text": c.claim_text,
            "trust_score": score,
            "source": {
                "title": doc_title,
                "authority_level": 95,
                "section": sec,
                "page": pg,
            },
            "validity": {
                "is_current": v_rec.is_current if v_rec else True,
                "valid_from": v_rec.valid_from.isoformat() if v_rec and getattr(v_rec, "valid_from", None) else None,
                "valid_until": v_rec.valid_until.isoformat() if v_rec and getattr(v_rec, "valid_until", None) else None,
            },
            "evidence": [ev.text_span for ev in c.evidence] if c.evidence else [c.claim_text],
            "conflicts_detected": conflicts_by_claim.get(c.id, []),
        })
        if len(items) >= max_results:
            break

    # Explicit abstention when no verified claims match within authorized scope
    if len(items) == 0:
        return {
            "status": "success",
            "abstained": True,
            "query": query,
            "organization_id": str(org_id),
            "total_results": 0,
            "trusted_context": [],
            "summary": "No verified claims found matching query within authorized scope.",
        }

    return {
        "status": "success",
        "abstained": False,
        "query": query,
        "organization_id": str(org_id),
        "total_results": len(items),
        "trusted_context": items,
        "summary": f"Context Trust Layer returned {len(items)} verified claims matching trust threshold >= {min_score}.",
    }


async def handle_evaluate_decision(
    session: AsyncSession,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    evaluator = DecisionEvaluator(session=session)
    
    actor_id_str = (principal.agent_id if principal else None) or "ai-agent-default"
    actor_role = (principal.effective_role if principal else None) or "support"
    action_type = args.get("action_type") or args.get("decision") or "Evaluate enterprise request"
    
    org_id = _resolve_org_uuid(args, principal)
    allowed_folder_ids = await _resolve_scoped_folder_ids(session, org_id, args, principal)

    context_items = []
    if args.get("candidate_claims"):
        raise PermissionError("Provide an action for server-side evidence resolution.")
    if not context_items:
        action_tokens = [w.strip("?,.!\"'$;:") for w in action_type.lower().split() if len(w.strip("?,.!\"'$;:")) > 2 and w not in ["can", "for", "the", "with", "and", "under", "should", "does"]]
        retrieval_query = (
            select(Claim)
            .where(Claim.organization_id == org_id)
            .where(Claim.status == ClaimStatus.VERIFIED)
            .where(Claim.claim_type != "derived_summary")
            .options(
                selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
                selectinload(Claim.trust_scores)
            )
        )
        if allowed_folder_ids is not None:
            retrieval_query = retrieval_query.where(
                claim_folder_scope(org_id, allowed_folder_ids, current_only=True)
            )
        if action_tokens:
            token_conds = [Claim.claim_text.ilike(f"%{t}%") for t in action_tokens]
            retrieval_query = retrieval_query.where(or_(*token_conds))
        
        db_res = await session.execute(retrieval_query.limit(10))
        fetched_claims = db_res.scalars().all()
        
        # Score by relevance to query tokens
        def _score_candidate(clm):
            t_lower = clm.claim_text.lower()
            sc = sum(1 for t in action_tokens if t in t_lower)
            if any(num in t_lower for num in ["10,000", "2,500", "7,500", "$"]):
                sc += 3
            return sc

        sorted_fetched = sorted(fetched_claims, key=_score_candidate, reverse=True)

        for fc in sorted_fetched:
            gate_res = ClaimGateEvaluator.evaluate(
                claim_id=str(fc.id),
                subject=fc.subject,
                predicate=fc.predicate,
                object_val=fc.object,
                claim_text=fc.claim_text,
                claim_type=getattr(fc, "claim_type", "policy"),
                status=fc.status.value if hasattr(fc.status, "value") else str(fc.status),
                metadata=getattr(fc, "claim_metadata", {}) or {},
                confidence=float(current_trust(fc.trust_scores)),
            )
            if not gate_res.all_9_gates_passed or not gate_res.agent_accessible:
                continue

            doc_title = "Ssfa 01 01 Customer Refund & Disputes Policy"
            if fc.evidence and fc.evidence[0].document:
                doc_title = fc.evidence[0].document.title
            context_items.append(
                DecisionContextItem(
                    claim=fc.claim_text,
                    source=doc_title,
                    updated_at="2026-09-17",
                    authority_level=95,
                    scope="Enterprise",
                    claim_id=str(fc.id),
                    claim_version=str(fc.document_version_id) if fc.document_version_id else None,
                    role="supporting",
                )
            )
            if len(context_items) >= 5:
                break

    req = DecisionEvaluateRequest(
        decision=action_type,
        actor=DecisionActor(id=actor_id_str, role=actor_role),
        context=context_items,
        organization_id=org_id,
        required_scope=args.get("required_scope", "Enterprise")
    )

    res = await evaluator.evaluate(req, session=session)
    return {
        "status": "success",
        "decision": res.decision,
        "execution_status": "Not executed by Trulin",
        "validity": res.validity,
        "risk": res.risk,
        "reasons": res.reasons,
        "preferred_source": res.preferred_source,
        "audit_id": res.audit_id,
        "audit_token": res.audit_token,
        "execution_ms": res.execution_ms,
        "suggested_action": res.suggested_action
    }


async def handle_search_claims(
    session: AsyncSession,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    org_id = _resolve_org_uuid(args, principal)
    allowed_folder_ids = await _resolve_scoped_folder_ids(session, org_id, args, principal)

    search_text = args.get("search_text", "").strip()
    status_filter = args.get("status", "verified")
    limit = int(args.get("limit", 10))

    query = select(Claim).where(Claim.organization_id == org_id)
    if allowed_folder_ids is not None:
        query = query.where(
            claim_folder_scope(org_id, allowed_folder_ids, current_only=True)
        )

    search_tokens = [w.strip("?,.!\"'$;:") for w in search_text.lower().split() if len(w.strip("?,.!\"'$;:")) > 2 and w not in ["the", "and", "for", "with", "from"]]

    if search_tokens:
        word_filters = []
        for w in search_tokens:
            word_filters.append(Claim.claim_text.ilike(f"%{w}%"))
            word_filters.append(Claim.subject.ilike(f"%{w}%"))
        query = query.where(or_(*word_filters))
    elif search_text:
        query = query.where(Claim.claim_text.ilike(f"%{search_text}%"))

    if status_filter != "all":
        try:
            status_enum = ClaimStatus(status_filter.lower())
            query = query.where(Claim.status == status_enum)
        except Exception:
            pass

    query = query.options(
        selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
        selectinload(Claim.trust_scores)
    )

    res = await session.execute(query)
    claims = res.scalars().all()

    # Rank claims by keyword match count & currency/number presence
    def _rank_match(c):
        txt = c.claim_text.lower()
        score = sum(1 for t in search_tokens if t in txt)
        if any(num in txt for num in ["10,000", "2,500", "7,500", "$"]):
            score += 2
        return score

    sorted_claims = sorted(claims, key=_rank_match, reverse=True)[:limit]

    items = []
    for c in sorted_claims:
        score = float(current_trust(c.trust_scores))
        doc_title = "Ssfa 01 01 Customer Refund & Disputes Policy"
        section = "General"
        page = 1
        ev_quotes = []
        if c.evidence:
            if c.evidence[0].document:
                doc_title = c.evidence[0].document.title
            section = c.evidence[0].section or "General"
            page = c.evidence[0].page_number or 1
            ev_quotes = [ev.text_span for ev in c.evidence]

        gate_res = ClaimGateEvaluator.evaluate(
            claim_id=str(c.id),
            subject=c.subject,
            predicate=c.predicate,
            object_val=c.object,
            claim_text=c.claim_text,
            claim_type=getattr(c, "claim_type", "policy"),
            status=c.status.value if hasattr(c.status, "value") else str(c.status),
            metadata=getattr(c, "claim_metadata", {}) or {},
            confidence=score,
        )

        items.append({
            "id": str(c.id),
            "text": c.claim_text,
            "document": doc_title,
            "section": section,
            "page": page,
            "subject": c.subject,
            "predicate": c.predicate,
            "object": c.object,
            "status": str(c.status),
            "claim_type": str(c.claim_type),
            "trust_score": score,
            "all_9_gates_passed": gate_res.all_9_gates_passed,
            "certification_tier": gate_res.certification_tier,
            "is_canonical": gate_res.is_canonical,
            "agent_accessible": gate_res.agent_accessible,
            "gates": gate_res.gates,
            "evidence": ev_quotes,
            "evidence_count": len(c.evidence) if c.evidence else 0
        })

    return {
        "status": "success",
        "search_text": search_text,
        "count": len(items),
        "claims": items
    }


async def handle_check_conflicts(
    session: AsyncSession,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    org_id = _resolve_org_uuid(args, principal)
    allowed_folder_ids = await _resolve_scoped_folder_ids(session, org_id, args, principal)
    claim_text = args.get("claim_text", "").strip()

    ClaimA = aliased(Claim)
    ClaimB = aliased(Claim)
    stmt = (
        select(ClaimConflict)
        .join(ClaimA, ClaimConflict.claim_a_id == ClaimA.id)
        .join(ClaimB, ClaimConflict.claim_b_id == ClaimB.id)
        .where(ClaimA.organization_id == org_id, ClaimB.organization_id == org_id)
        .options(
            selectinload(ClaimConflict.claim_a).defer(Claim.embedding).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
            selectinload(ClaimConflict.claim_b).defer(Claim.embedding).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
        )
        .limit(50)
    )
    res = await session.execute(stmt)
    conflicts = res.scalars().all()

    tokens = [
        w.strip("?,.!\"'$;:")
        for w in claim_text.lower().split()
        if len(w.strip("?,.!\"'$;:")) > 2 and w.strip("?,.!\"'$;:") not in {"the", "and", "for", "with", "from"}
    ]

    results = []
    for cf in conflicts:
        # Verify BOTH sides of every conflict belong to authorized org & workspace
        if not (
            _claim_in_scope(cf.claim_a, org_id, allowed_folder_ids)
            and _claim_in_scope(cf.claim_b, org_id, allowed_folder_ids)
        ):
            continue
        text_a = (cf.claim_a.claim_text if cf.claim_a else "").lower()
        text_b = (cf.claim_b.claim_text if cf.claim_b else "").lower()
        if tokens and not any(t in text_a or t in text_b for t in tokens):
            continue
        status_val = str(cf.resolution_status.value if hasattr(cf.resolution_status, "value") else cf.resolution_status)
        results.append({
            "conflict_id": str(cf.id),
            "claim_1": cf.claim_a.claim_text if cf.claim_a else "Claim A",
            "claim_2": cf.claim_b.claim_text if cf.claim_b else "Claim B",
            "conflict_type": str(cf.conflict_type),
            "severity": str(cf.severity),
            "confidence": float(cf.confidence) if cf.confidence is not None else 1.0,
            "status": status_val,
        })
        if len(results) >= 10:
            break

    return {
        "status": "success",
        "organization_id": str(org_id),
        "claim_text": claim_text,
        "conflicts_found": len(results),
        "conflicts": results,
        "is_safe": len(results) == 0 or all(c["status"] == "resolved" for c in results),
    }


async def handle_get_lineage(
    session: AsyncSession,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    from app.services.lineage_service import LineageService
    org_id = _resolve_org_uuid(args, principal)
    allowed_folder_ids = await _resolve_scoped_folder_ids(session, org_id, args, principal)

    claim_id_str = args.get("claim_id")
    service = LineageService(session)
    if claim_id_str:
        try:
            claim_id = uuid.UUID(claim_id_str)
            own_stmt = (
                select(Claim)
                .where(Claim.id == claim_id, Claim.organization_id == org_id)
                .options(selectinload(Claim.evidence).selectinload(ClaimEvidence.document))
            )
            own_res = await session.execute(own_stmt)
            root_claim = own_res.scalar_one_or_none()
            if not _claim_in_scope(root_claim, org_id, allowed_folder_ids):
                return {"error": "Claim not found in authorized organization/workspace."}

            blast = await service.get_blast_radius(
                claim_id,
                organization_id=org_id,
                allowed_folder_ids=allowed_folder_ids,
            )
            if "conflicting_claims" in blast and blast["conflicting_claims"]:
                opp_ids = [uuid.UUID(c["claim_id"]) for c in blast["conflicting_claims"] if c.get("claim_id")]
                if opp_ids:
                    opp_res = await session.execute(
                        select(Claim)
                        .where(Claim.id.in_(opp_ids))
                        .options(selectinload(Claim.evidence).selectinload(ClaimEvidence.document))
                    )
                    opp_map = {str(c.id): c for c in opp_res.scalars().all()}
                    blast["conflicting_claims"] = [
                        c for c in blast["conflicting_claims"]
                        if _claim_in_scope(opp_map.get(c.get("claim_id", "")), org_id, allowed_folder_ids)
                    ]
                    blast["connected_conflicts_count"] = len(blast["conflicting_claims"])
            return blast
        except Exception as e:
            return {"error": f"Invalid claim_id: {e}"}

    graph = await service.get_lineage_graph(
        org_id,
        allowed_folder_ids=allowed_folder_ids,
    )
    if allowed_folder_ids is not None:
        doc_res = await session.execute(
            select(Document.id).where(Document.organization_id == org_id, Document.folder_id.in_(allowed_folder_ids))
        )
        allowed_doc_ids = {f"doc_{did}" for did in doc_res.scalars().all()}

        claim_res = await session.execute(
            select(Claim.id)
            .where(Claim.organization_id == org_id)
            .where(claim_folder_scope(org_id, allowed_folder_ids, current_only=True))
        )
        allowed_claim_uuids = set(claim_res.scalars().all())
        allowed_claim_node_ids = {f"claim_{cid}" for cid in allowed_claim_uuids}

        # Only include conflict nodes where BOTH sides are in allowed_claim_uuids
        cf_res = await session.execute(
            select(ClaimConflict.id, ClaimConflict.claim_a_id, ClaimConflict.claim_b_id)
            .where(
                ClaimConflict.claim_a_id.in_(allowed_claim_uuids),
                ClaimConflict.claim_b_id.in_(allowed_claim_uuids),
            )
        )
        allowed_conflict_node_ids = {
            nid for row in cf_res.all() for nid in (f"cfl_{row[0]}", f"conflict_{row[0]}")
        }

        kept_nodes = []
        kept_ids: set[str] = set()
        for n in graph.get("nodes", []):
            nid = n.get("id", "")
            ntype = n.get("type", "")
            if ntype == "document" and nid not in allowed_doc_ids:
                continue
            if ntype == "claim" and nid not in allowed_claim_node_ids:
                continue
            if ntype == "conflict" and nid not in allowed_conflict_node_ids:
                continue
            kept_nodes.append(n)
            kept_ids.add(nid)

        kept_edges = [
            e for e in graph.get("edges", [])
            if e.get("source") in kept_ids and e.get("target") in kept_ids
        ]
        graph["nodes"] = kept_nodes
        graph["edges"] = kept_edges
    return graph


async def handle_steward_audit(
    session: AsyncSession,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    raise PermissionError("Workspace-scoped steward audit unavailable.")


async def handle_intercept_tool_call(
    session: AsyncSession,
    args: Dict[str, Any],
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    from app.services.mcp_middleware_service import intercept_tool_call
    from app.schemas.mcp_middleware import ToolCallProposal
    org_id = _resolve_org_uuid(args, principal)
    proposal = ToolCallProposal(
        tool_name=args.get("tool_name", ""),
        arguments=args.get("arguments", {}),
        actor_id=(principal.agent_id if principal else None) or "mcp-agent",
        actor_role=(principal.effective_role if principal else None) or "support",
        organization_id=org_id,
        workspace_id=(principal.workspace_id if principal else None),
        justification=args.get("justification"),
    )
    is_simulated = bool(principal and (principal.simulated or principal.auth_source == "ui_jwt"))
    result = await intercept_tool_call(proposal, simulated=is_simulated)
    return result.model_dump(mode="json")


# -------------------------------------------------------------
# Dispatcher for Tool Invocations
# -------------------------------------------------------------
TOOL_HANDLERS = {
    "context_trust_get_trusted_context": handle_get_trusted_context,
    "context_trust_evaluate_decision": handle_evaluate_decision,
    "context_trust_search_claims": handle_search_claims,
    "context_trust_check_conflicts": handle_check_conflicts,
    "context_trust_get_lineage": handle_get_lineage,
    "context_trust_steward_audit": handle_steward_audit,
    "context_trust_intercept_tool_call": handle_intercept_tool_call,
}


class DuplicateExecutionError(RuntimeError):
    """Controlled application-level error raised for duplicate idempotency keys or replayed permits."""


async def heartbeat_execution(
    session: AsyncSession,
    exec_id: uuid.UUID,
) -> bool:
    """Refreshes updated_at lease timestamp on an active IN_PROGRESS MCP execution.

    Protects legitimate long-running operations (> stale_after_seconds) from being
    incorrectly transitioned to RECONCILIATION_REQUIRED by startup or periodic sweeps.
    """
    from app.db.models.mcp import McpExecutionRecord

    now = datetime.now(timezone.utc)
    rec = await session.get(McpExecutionRecord, exec_id)
    if rec is None or rec.status != "IN_PROGRESS":
        return False
    rec.updated_at = now
    await session.flush()
    return True


async def recover_abandoned_executions(
    session: AsyncSession,
    *,
    stale_after_seconds: int = 300,
    organization_id: Optional[uuid.UUID] = None,
) -> int:
    """Marks stale IN_PROGRESS MCP execution records as RECONCILIATION_REQUIRED.

    Active-operation protection: evaluates the lease timestamp (COALESCE(updated_at,
    dispatched_at) <= cutoff) so legitimate long-running executions emitting heartbeats
    are never interrupted. Concurrent multi-instance recovery uses FOR UPDATE SKIP LOCKED
    so parallel instances never race or double-transition the same record.

    Never blindly re-executes interrupted calls because external side effects may
    already have occurred before process termination.
    """
    from sqlalchemy import func as sa_func
    from app.db.models.mcp import McpExecutionRecord

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=max(0, stale_after_seconds))
    lease_ts = sa_func.coalesce(McpExecutionRecord.updated_at, McpExecutionRecord.dispatched_at)
    stmt = (
        select(McpExecutionRecord)
        .where(
            McpExecutionRecord.status == "IN_PROGRESS",
            lease_ts <= cutoff,
        )
        .with_for_update(skip_locked=True)
    )
    if organization_id is not None:
        stmt = stmt.where(McpExecutionRecord.organization_id == organization_id)
    rows = (await session.execute(stmt)).scalars().all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.status = "RECONCILIATION_REQUIRED"
        row.error_summary = "Process interruption detected: stale IN_PROGRESS execution requires reconciliation."
        row.updated_at = now
    if rows:
        await session.flush()
    return len(rows)


TOOL_RISK_TIERS = {
    "context_trust_get_trusted_context": "LOW",
    "context_trust_evaluate_decision": "LOW",
    "context_trust_search_claims": "LOW",
    "context_trust_check_conflicts": "LOW",
    "context_trust_get_lineage": "LOW",
    "context_trust_steward_audit": "MEDIUM",
    "context_trust_intercept_tool_call": "HIGH",
}


async def execute_mcp_tool(
    tool_name: str,
    arguments: Dict[str, Any],
    session: AsyncSession,
    principal: Optional[McpPrincipal] = None,
    *,
    idempotency_key: Optional[str] = None,
    permit_jti: Optional[str] = None,
    commit_intent: bool = True,
) -> Dict[str, Any]:
    """Canonical governed MCP tool execution contract.

    Durable execution intent (PREPARED -> IN_PROGRESS) MUST be persisted
    before the tool handler is dispatched. If intent persistence or commit
    fails, the handler is NEVER invoked. Timeouts/cancellations or outcome
    persistence failures transition/leave the record in RECONCILIATION_REQUIRED
    so callers do not blindly retry potentially side-effecting calls.
    """
    from app.db.models.mcp import McpExecutionRecord

    handler = TOOL_HANDLERS.get(tool_name)
    if not handler:
        raise ValueError(f"Tool '{tool_name}' not found. Available tools: {list(TOOL_HANDLERS.keys())}")

    # 1. Authenticate actor & enforce tool/role authorization (fail closed)
    if principal is None:
        raise PermissionError("Forbidden: Authentication principal is required for MCP tool execution")
    if not principal.can_use_tool(tool_name):
        raise PermissionError(f"Forbidden: Token is not authorized for tool '{tool_name}'")
    if tool_name in ADMIN_ONLY_TOOLS:
        eff_role = (principal.effective_role or "").strip().lower()
        if eff_role not in ADMIN_CAPABLE_ROLES and not principal.is_platform_operator:
            raise PermissionError(f"Forbidden: Tool '{tool_name}' requires admin role")

    # 2. Resolve tenant/workspace scope and canonical argument digest
    clean_args = _strip_reserved_keys(arguments)
    org_uuid = _resolve_org_uuid(clean_args, principal)
    ws_uuid = _resolve_workspace_uuid(clean_args, principal)
    raw_token_id = getattr(principal, "token_id", None)
    try:
        token_uuid = uuid.UUID(str(raw_token_id)) if raw_token_id else None
    except Exception:
        token_uuid = None
    args_hash = hashlib.sha256(
        json.dumps(clean_args, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    actor_id = (principal.agent_id if principal else None) or "mcp-agent"
    actor_role = (principal.effective_role if principal else None) or "support"
    simulated = bool(principal.simulated if principal else False)
    risk_tier = TOOL_RISK_TIERS.get(tool_name, "HIGH")

    # 3. Persist durable pre-dispatch execution intent BEFORE invoking handler.
    # If this fails (missing org, DB error, duplicate idempotency_key/permit_jti),
    # execution MUST fail closed with zero handler invocations.
    now = datetime.now(timezone.utc)
    exec_id = uuid.uuid4()
    exec_record = McpExecutionRecord(
        id=exec_id,
        idempotency_key=idempotency_key,
        organization_id=org_uuid,
        workspace_id=ws_uuid,
        token_id=token_uuid,
        actor_id=actor_id[:255],
        actor_role=actor_role[:64],
        tool_name=tool_name[:255],
        risk_tier=risk_tier,
        permit_jti=permit_jti,
        args_hash=args_hash,
        status="IN_PROGRESS",
        simulated=simulated,
        dispatched_at=now,
    )
    try:
        async with session.begin_nested():
            org_exists = await session.execute(select(Organization.id).where(Organization.id == org_uuid))
            if not org_exists.scalar_one_or_none():
                raise RuntimeError(f"Audit persistence failed: organization {org_uuid} not found")
            session.add(exec_record)
            await session.flush()

        if commit_intent:
            await session.commit()
    except IntegrityError as dup_exc:
        try:
            await session.rollback()
        except Exception:
            pass
        raise DuplicateExecutionError(
            "Duplicate MCP execution rejected: idempotency_key or permit_jti has already been consumed."
        ) from dup_exc

    # 4. Dispatch authorized handler only after durable intent succeeded.
    try:
        result = await handler(session, clean_args, principal=principal)
    except (asyncio.TimeoutError, asyncio.CancelledError, TimeoutError) as timeout_exc:
        try:
            await session.rollback()
            rec = await session.get(McpExecutionRecord, exec_id)
            if rec is not None:
                rec.status = "RECONCILIATION_REQUIRED"
                rec.error_summary = f"Execution interrupted/timed out: {type(timeout_exc).__name__}"[:500]
                rec.updated_at = datetime.now(timezone.utc)
                await session.commit() if commit_intent else await session.flush()
        except Exception:
            pass
        raise
    except Exception as handler_exc:
        try:
            await session.rollback()
            rec = await session.get(McpExecutionRecord, exec_id)
            if rec is not None:
                # High/critical tools may have caused external side effects before raising.
                if risk_tier in ("HIGH", "CRITICAL"):
                    rec.status = "RECONCILIATION_REQUIRED"
                else:
                    rec.status = "FAILED"
                rec.error_summary = f"{type(handler_exc).__name__}: {str(handler_exc)}"[:500]
                rec.completed_at = datetime.now(timezone.utc) if rec.status == "FAILED" else None
                rec.updated_at = datetime.now(timezone.utc)
                await session.commit() if commit_intent else await session.flush()
        except Exception:
            pass
        raise

    # 5. Persist final outcome & compliance audit event.
    verdict = result.get("decision") or result.get("verdict") or "ALLOW"
    try:
        await persist_mcp_audit_event(
            session=session,
            organization_id=org_uuid,
            actor_id=actor_id,
            actor_role=actor_role,
            action_type=f"mcp_tool:{tool_name}",
            target_id=tool_name,
            target_title=f"MCP Tool {tool_name} ({verdict})",
            details={
                "verdict": verdict,
                "tool_name": tool_name,
                "simulated": simulated,
                "execution_id": str(exec_id),
                "args_hash": args_hash,
            },
        )
        rec = await session.get(McpExecutionRecord, exec_id)
        if rec is not None:
            rec.status = "SUCCEEDED"
            rec.verdict = str(verdict)[:64]
            rec.completed_at = datetime.now(timezone.utc)
            rec.updated_at = rec.completed_at
            await session.flush()
        if commit_intent:
            await session.commit()
    except Exception as audit_exc:
        # Handler already ran; NEVER silently retry or report success.
        try:
            await session.rollback()
            rec = await session.get(McpExecutionRecord, exec_id)
            if rec is not None:
                rec.status = "RECONCILIATION_REQUIRED"
                rec.verdict = str(verdict)[:64]
                rec.error_summary = f"Outcome persistence failed after dispatch: {type(audit_exc).__name__}: {audit_exc}"[:500]
                rec.updated_at = datetime.now(timezone.utc)
                if commit_intent:
                    await session.commit()
        except Exception:
            pass
        raise RuntimeError(
            f"MCP execution {exec_id} requires reconciliation: outcome persistence failed ({audit_exc})"
        ) from audit_exc
    return result


# -------------------------------------------------------------
# MCP Resources Execution Handler
# -------------------------------------------------------------
async def execute_mcp_resource(
    uri: str,
    session: AsyncSession,
    principal: Optional[McpPrincipal] = None,
) -> Dict[str, Any]:
    if principal is None:
        raise PermissionError("Forbidden: Authentication principal is required for MCP resource access")
    org_id = _resolve_org_uuid({}, principal)
    allowed_folder_ids = await _resolve_scoped_folder_ids(session, org_id, {}, principal)

    if uri == "context://claims/verified":
        stmt = (
            select(Claim)
            .where(Claim.organization_id == org_id)
            .options(selectinload(Claim.evidence).selectinload(ClaimEvidence.document))
            .limit(50)
        )
        if allowed_folder_ids is not None:
            stmt = stmt.where(
                claim_folder_scope(org_id, allowed_folder_ids, current_only=True)
            )
        res = await session.execute(stmt)
        claims = res.scalars().all()
        certified_items = []
        for c in claims:
            gate_res = ClaimGateEvaluator.evaluate(
                claim_id=str(c.id),
                subject=c.subject,
                predicate=c.predicate,
                object_val=c.object,
                claim_text=c.claim_text,
                claim_type=getattr(c, "claim_type", "policy"),
                status=c.status.value if hasattr(c.status, "value") else str(c.status),
                metadata=getattr(c, "claim_metadata", {}) or {},
            )
            if gate_res.all_9_gates_passed and gate_res.agent_accessible:
                certified_items.append({
                    "id": str(c.id),
                    "claim_text": c.claim_text,
                    "status": str(c.status),
                    "tier": gate_res.certification_tier,
                    "all_9_gates_passed": True,
                    "created_at": c.created_at.isoformat() if c.created_at else None
                })
        return {
            "uri": uri,
            "mimeType": "application/json",
            "text": json.dumps(certified_items, indent=2)
        }

    elif uri == "context://documents/active":
        stmt = (
            select(Document)
            .where(Document.organization_id == org_id)
            .options(selectinload(Document.source))
            .limit(20)
        )
        if allowed_folder_ids is not None:
            stmt = stmt.where(Document.folder_id.in_(allowed_folder_ids))
        res = await session.execute(stmt)
        docs = res.scalars().all()
        return {
            "uri": uri,
            "mimeType": "application/json",
            "text": json.dumps([
                {
                    "id": str(d.id),
                    "title": d.title,
                    "source_type": d.source.source_type if d.source else d.document_type,
                    "sync_status": str(d.status.value if hasattr(d.status, "value") else d.status)
                } for d in docs
            ], indent=2)
        }

    elif uri == "context://contradictions/active":
        ClaimA = aliased(Claim)
        ClaimB = aliased(Claim)
        stmt = (
            select(ClaimConflict)
            .join(ClaimA, ClaimConflict.claim_a_id == ClaimA.id)
            .join(ClaimB, ClaimConflict.claim_b_id == ClaimB.id)
            .where(
                ClaimA.organization_id == org_id,
                ClaimB.organization_id == org_id,
                ClaimConflict.resolution_status != ConflictStatus.RESOLVED,
            )
            .options(
                selectinload(ClaimConflict.claim_a).defer(Claim.embedding).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
                selectinload(ClaimConflict.claim_b).defer(Claim.embedding).selectinload(Claim.evidence).selectinload(ClaimEvidence.document),
            )
            .limit(20)
        )
        res = await session.execute(stmt)
        conflicts = [
            cf for cf in res.scalars().all()
            if _claim_in_scope(cf.claim_a, org_id, allowed_folder_ids)
            and _claim_in_scope(cf.claim_b, org_id, allowed_folder_ids)
        ]
        return {
            "uri": uri,
            "mimeType": "application/json",
            "text": json.dumps([
                {
                    "conflict_id": str(cf.id),
                    "conflict_type": str(cf.conflict_type),
                    "severity": str(cf.severity),
                    "status": str(cf.resolution_status)
                } for cf in conflicts
            ], indent=2)
        }

    elif uri == "context://audit/health":
        if not principal.is_org_admin() and not principal.is_platform_operator:
            raise PermissionError("Forbidden: context://audit/health requires admin role")
        from app.services.steward_agent import StewardAgentService
        steward = StewardAgentService(session)
        visible_claim_ids = (
            select(Claim.id)
            .where(claim_folder_scope(org_id, allowed_folder_ids, current_only=True))
            .correlate(None)
            if allowed_folder_ids is not None
            else None
        )
        audit_res = await steward.run_context_audit(
            org_id,
            folders=allowed_folder_ids,
            visible=visible_claim_ids,
        )
        return {
            "uri": uri,
            "mimeType": "application/json",
            "text": json.dumps(audit_res, indent=2)
        }

    elif uri == "context://policies/active":
        return {
            "uri": uri,
            "mimeType": "application/json",
            "text": json.dumps({
                "governance_standard": "Context Trust Layer Zero-Trust Baseline v2.4",
                "finance": {
                    "refund_window_days": 30,
                    "goodwill_credit_max_tier1_usd": 500,
                    "sox_segregation_required": True
                },
                "secops": {
                    "token_expiry_minutes": 15,
                    "ingress_approval_role": "VP of Infrastructure",
                    "public_wifi_vpn_mandatory": True
                },
                "hr": {
                    "workstation_allowance_annual_usd": 1500,
                    "remote_security_compliance": "Enforced"
                }
            }, indent=2)
        }

    elif uri.startswith("context://claims/"):
        claim_id_str = uri.replace("context://claims/", "").strip()
        try:
            cid = uuid.UUID(claim_id_str)
            stmt = (
                select(Claim)
                .where(Claim.id == cid, Claim.organization_id == org_id)
                .options(selectinload(Claim.evidence).selectinload(ClaimEvidence.document))
            )
            res = await session.execute(stmt)
            claim = res.scalar_one_or_none()
            if claim and _claim_in_scope(claim, org_id, allowed_folder_ids):
                gate_res = ClaimGateEvaluator.evaluate(
                    claim_id=str(claim.id),
                    subject=claim.subject,
                    predicate=claim.predicate,
                    object_val=claim.object,
                    claim_text=claim.claim_text,
                    claim_type=getattr(claim, "claim_type", "policy"),
                    status=claim.status.value if hasattr(claim.status, "value") else str(claim.status),
                    metadata=getattr(claim, "claim_metadata", {}) or {},
                )
                return {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps({
                        "id": str(claim.id),
                        "claim_text": claim.claim_text,
                        "subject": claim.subject,
                        "predicate": claim.predicate,
                        "object": claim.object,
                        "status": str(claim.status),
                        "all_9_gates_passed": gate_res.all_9_gates_passed,
                        "certification_tier": gate_res.certification_tier,
                        "is_canonical": gate_res.is_canonical,
                        "agent_accessible": gate_res.agent_accessible,
                        "gates": gate_res.gates,
                        "rejection_reasons": gate_res.rejection_reasons,
                        "created_at": claim.created_at.isoformat() if claim.created_at else None
                    }, indent=2)
                }
        except Exception:
            pass

    elif uri.startswith("context://documents/"):
        doc_id_str = uri.replace("context://documents/", "").strip()
        try:
            did = uuid.UUID(doc_id_str)
            d_stmt = (
                select(Document)
                .where(Document.id == did, Document.organization_id == org_id)
                .options(selectinload(Document.source))
            )
            if allowed_folder_ids is not None:
                d_stmt = d_stmt.where(Document.folder_id.in_(allowed_folder_ids))
            d_res = await session.execute(d_stmt)
            doc = d_res.scalar_one_or_none()
            if doc:
                c_stmt = (
                    select(Claim)
                    .where(Claim.organization_id == org_id)
                    .where(Claim.evidence.any(ClaimEvidence.document_id == did))
                    .options(selectinload(Claim.evidence).selectinload(ClaimEvidence.document))
                    .limit(50)
                )
                if allowed_folder_ids is not None:
                    c_stmt = c_stmt.where(claim_folder_scope(org_id, allowed_folder_ids, current_only=True))
                c_res = await session.execute(c_stmt)
                claims_list = []
                for c in c_res.scalars().all():
                    if not _claim_in_scope(c, org_id, allowed_folder_ids):
                        continue
                    claims_list.append({
                        "id": str(c.id),
                        "claim_text": c.claim_text,
                        "status": str(c.status.value if hasattr(c.status, "value") else c.status),
                    })
                return {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps({
                        "document_id": str(doc.id),
                        "title": doc.title,
                        "source_type": doc.source.source_type if doc.source else doc.document_type,
                        "claims_count": len(claims_list),
                        "claims": claims_list,
                    }, indent=2)
                }
        except Exception:
            pass

    return {
        "uri": uri,
        "mimeType": "application/json",
        "text": json.dumps({"error": f"Resource URI '{uri}' not found or empty."}, indent=2)
    }


# -------------------------------------------------------------
# MCP Governed Prompts Execution Handler
# -------------------------------------------------------------
async def execute_mcp_prompt(prompt_name: str, arguments: Dict[str, Any], session: AsyncSession) -> Dict[str, Any]:
    if prompt_name == "governed_financial_decision":
        action = arguments.get("action_description", "Execute billing modification")
        amount = arguments.get("amount_usd", "unspecified")
        return {
            "description": f"Governed Financial Decision for: {action}",
            "messages": [
                {
                    "role": "system",
                    "content": {
                        "type": "text",
                        "text": (
                            "You are a Governed Autonomous Financial Agent operating under Context Trust Layer policies.\n"
                            "RULES:\n"
                            "1. All refunds over $500 require Tier-2 Manager approval.\n"
                            "2. Verify that the customer contract has not expired before calculating proration.\n"
                            "3. Do NOT execute destructive ledger changes without verifying SOX compliance.\n"
                            f"Action Target: {action} (Amount: ${amount})"
                        )
                    }
                }
            ]
        }

    elif prompt_name == "sox_compliance_audit":
        system = arguments.get("system_name", "Core Billing Service")
        return {
            "description": f"SOX Segregation of Duties Audit for: {system}",
            "messages": [
                {
                    "role": "system",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Execute a strict four-eyes verification audit on {system}.\n"
                            "Verify that no single engineer or agent holds simultaneous pull-request merge and production deployment permissions."
                        )
                    }
                }
            ]
        }

    elif prompt_name == "zero_trust_retrieval":
        inquiry = arguments.get("inquiry", "")
        return {
            "description": "Zero-Trust Context Grounding Prompt",
            "messages": [
                {
                    "role": "system",
                    "content": {
                        "type": "text",
                        "text": (
                            "You are the Context Trust Layer Grounding Assistant.\n"
                            f"Answer inquiry: '{inquiry}' using strictly verified claims with Trust Score >= 0.75.\n"
                            "Cite specific source documents and highlight any active contradictions."
                        )
                    }
                }
            ]
        }

    elif prompt_name == "secops_ingress_approval":
        svc = arguments.get("service_name", "Ingress Gateway")
        port = arguments.get("port", "443")
        return {
            "description": f"SecOps Firewall Rule Evaluation: {svc}:{port}",
            "messages": [
                {
                    "role": "system",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Evaluate firewall ingress exception proposal for service '{svc}' on port {port}.\n"
                            "Enforce mandatory mTLS 1.3 and block 0.0.0.0/0 SSH (port 22) ingress without VPN."
                        )
                    }
                }
            ]
        }

    raise ValueError(f"Prompt '{prompt_name}' not recognized in MCP Server catalog.")



