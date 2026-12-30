import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.decision_vocabulary import is_review_required_verdict
from app.db.models.mcp import McpTelemetryEventRow


def _hash_args(arguments: Optional[Dict[str, Any]]) -> str:
    canonical = json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


class MCPTelemetryEvent(BaseModel):
    """Audit event record intended to support compliance review (not proof of regulatory compliance)."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    organization_id: Optional[str] = None
    tool_name: str
    client_type: str = "Claude Desktop"
    actor_id: str = "mcp-agent"
    actor_role: str = "support"
    simulated: bool = False
    arguments: Dict[str, Any] = Field(default_factory=dict)
    verdict: str = "ALLOW"  # "ALLOW", "BLOCK", "REVIEW", "SUCCESS", "ERROR"
    trust_score: float = 0.90
    latency_ms: float = 42.0
    error: Optional[str] = None
    response_summary: Optional[str] = None


class MCPTelemetryStats(BaseModel):
    total_invocations: int
    allowed_count: int
    blocked_count: int
    review_count: int
    avg_latency_ms: float
    avg_trust_score: float
    active_connections: int


class MCPTelemetryService:
    _instance = None
    _events: List[MCPTelemetryEvent] = []
    _max_events = 300

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(MCPTelemetryService, cls).__new__(cls)
            cls._instance._events = []
        return cls._instance

    def record_event(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        client_type: str = "Claude Desktop",
        actor_id: str = "mcp-agent",
        actor_role: str = "support",
        verdict: str = "ALLOW",
        trust_score: float = 0.90,
        latency_ms: float = 30.0,
        error: Optional[str] = None,
        response_summary: Optional[str] = None,
        organization_id: Optional[str] = None,
        simulated: bool = False,
    ) -> MCPTelemetryEvent:
        event = MCPTelemetryEvent(
            id=str(uuid.uuid4()),
            timestamp=datetime.now(timezone.utc),
            organization_id=organization_id,
            tool_name=tool_name,
            client_type=client_type,
            actor_id=actor_id,
            actor_role=actor_role,
            simulated=simulated,
            arguments=arguments,
            verdict=verdict,
            trust_score=trust_score,
            latency_ms=latency_ms,
            error=error,
            response_summary=response_summary,
        )
        self._events.insert(0, event)
        if len(self._events) > self._max_events:
            self._events.pop()
        return event

    def get_events(
        self,
        limit: int = 100,
        tool_filter: Optional[str] = None,
        organization_id: Optional[str] = None,
    ) -> List[MCPTelemetryEvent]:
        if not organization_id:
            return []
        events = [e for e in self._events if e.organization_id == organization_id]
        if tool_filter and tool_filter != "all":
            events = [
                e for e in events
                if e.tool_name == tool_filter or e.client_type.lower() == tool_filter.lower()
            ]
        return events[:limit]

    def get_stats(self, organization_id: Optional[str] = None) -> MCPTelemetryStats:
        if not organization_id:
            return MCPTelemetryStats(
                total_invocations=0,
                allowed_count=0,
                blocked_count=0,
                review_count=0,
                avg_latency_ms=0.0,
                avg_trust_score=0.0,
                active_connections=0,
            )
        events = [e for e in self._events if e.organization_id == organization_id]
        if not events:
            return MCPTelemetryStats(
                total_invocations=0,
                allowed_count=0,
                blocked_count=0,
                review_count=0,
                avg_latency_ms=0.0,
                avg_trust_score=0.0,
                active_connections=0,
            )

        allowed = sum(1 for e in events if e.verdict in ("ALLOW", "PERMIT", "SUCCESS"))
        blocked = sum(1 for e in events if e.verdict in ("BLOCK", "ERROR"))
        review = sum(1 for e in events if is_review_required_verdict(e.verdict))
        avg_lat = sum(e.latency_ms for e in events) / len(events)
        avg_trust = sum(e.trust_score for e in events) / len(events)

        return MCPTelemetryStats(
            total_invocations=len(events),
            allowed_count=allowed,
            blocked_count=blocked,
            review_count=review,
            avg_latency_ms=round(avg_lat, 1),
            avg_trust_score=round(avg_trust, 2),
            active_connections=len(set(e.client_type for e in events[:20])),
        )

    def clear(self, organization_id: Optional[str] = None) -> int:
        if not organization_id:
            return 0
        before = len(self._events)
        self._events = [e for e in self._events if e.organization_id != organization_id]
        return before - len(self._events)

    async def record_event_db(
        self,
        db: AsyncSession,
        tool_name: str,
        arguments: Dict[str, Any],
        client_type: str = "REST Client",
        actor_id: str = "mcp-agent",
        actor_role: str = "support",
        verdict: str = "ALLOW",
        trust_score: float = 0.90,
        latency_ms: float = 0.0,
        error: Optional[str] = None,
        response_summary: Optional[str] = None,
        organization_id: Optional[str] = None,
        simulated: bool = False,
    ) -> MCPTelemetryEvent:
        """Records event to both PostgreSQL (durable, multi-worker safe) and in-memory buffer."""
        evt = self.record_event(
            tool_name=tool_name,
            arguments=arguments,
            client_type=client_type,
            actor_id=actor_id,
            actor_role=actor_role,
            verdict=verdict,
            trust_score=trust_score,
            latency_ms=latency_ms,
            error=error,
            response_summary=response_summary,
            organization_id=organization_id,
            simulated=simulated,
        )
        try:
            org_uuid = uuid.UUID(str(organization_id)) if organization_id else None
        except Exception:
            org_uuid = None
        row = McpTelemetryEventRow(
            id=uuid.UUID(evt.id),
            organization_id=org_uuid,
            tool_name=tool_name[:255],
            client_type=(client_type or "REST Client")[:120],
            actor_id=(actor_id or "mcp-agent")[:255],
            actor_role=(actor_role or "support")[:64],
            simulated=bool(simulated),
            args_hash=_hash_args(arguments),
            verdict=(verdict or "ALLOW")[:64],
            trust_score=float(trust_score),
            latency_ms=float(latency_ms),
            error=error,
            response_summary=response_summary,
            created_at=evt.timestamp,
        )
        try:
            db.add(row)
            await db.commit()
        except Exception:
            await db.rollback()
            raise
        return evt

    async def get_events_db(
        self,
        db: AsyncSession,
        limit: int = 50,
        tool_filter: Optional[str] = None,
        organization_id: Optional[str] = None,
    ) -> List[MCPTelemetryEvent]:
        if not organization_id:
            return []
        try:
            org_uuid = uuid.UUID(str(organization_id))
        except Exception:
            return []
        stmt = (
            select(McpTelemetryEventRow)
            .where(McpTelemetryEventRow.organization_id == org_uuid)
            .order_by(McpTelemetryEventRow.created_at.desc())
            .limit(limit)
        )
        if tool_filter and tool_filter != "all":
            stmt = stmt.where(
                or_(
                    McpTelemetryEventRow.tool_name == tool_filter,
                    McpTelemetryEventRow.client_type.ilike(tool_filter),
                )
            )
        res = await db.execute(stmt)
        rows = res.scalars().all()
        return [
            MCPTelemetryEvent(
                id=str(r.id),
                timestamp=r.created_at,
                organization_id=str(r.organization_id) if r.organization_id else None,
                tool_name=r.tool_name,
                client_type=r.client_type,
                actor_id=r.actor_id,
                actor_role=r.actor_role,
                simulated=bool(r.simulated),
                arguments={"args_hash": r.args_hash} if r.args_hash else {},
                verdict=r.verdict,
                trust_score=float(r.trust_score),
                latency_ms=float(r.latency_ms),
                error=r.error,
                response_summary=r.response_summary,
            )
            for r in rows
        ]

    async def get_stats_db(
        self,
        db: AsyncSession,
        organization_id: Optional[str] = None,
    ) -> MCPTelemetryStats:
        if not organization_id:
            return MCPTelemetryStats(
                total_invocations=0,
                allowed_count=0,
                blocked_count=0,
                review_count=0,
                avg_latency_ms=0.0,
                avg_trust_score=0.0,
                active_connections=0,
            )
        try:
            org_uuid = uuid.UUID(str(organization_id))
        except Exception:
            return MCPTelemetryStats(
                total_invocations=0,
                allowed_count=0,
                blocked_count=0,
                review_count=0,
                avg_latency_ms=0.0,
                avg_trust_score=0.0,
                active_connections=0,
            )
        res = await db.execute(
            select(McpTelemetryEventRow).where(McpTelemetryEventRow.organization_id == org_uuid)
        )
        rows = res.scalars().all()
        if not rows:
            return MCPTelemetryStats(
                total_invocations=0,
                allowed_count=0,
                blocked_count=0,
                review_count=0,
                avg_latency_ms=0.0,
                avg_trust_score=0.0,
                active_connections=0,
            )
        allowed = sum(1 for r in rows if r.verdict in ("ALLOW", "PERMIT", "SUCCESS"))
        blocked = sum(1 for r in rows if r.verdict in ("BLOCK", "ERROR"))
        review = sum(1 for r in rows if is_review_required_verdict(r.verdict))
        avg_lat = sum(float(r.latency_ms) for r in rows) / len(rows)
        avg_trust = sum(float(r.trust_score) for r in rows) / len(rows)
        return MCPTelemetryStats(
            total_invocations=len(rows),
            allowed_count=allowed,
            blocked_count=blocked,
            review_count=review,
            avg_latency_ms=round(avg_lat, 1),
            avg_trust_score=round(avg_trust, 2),
            active_connections=len(set(r.client_type for r in rows[:20])),
        )

    async def clear_db(self, db: AsyncSession, organization_id: Optional[str] = None) -> int:
        if not organization_id:
            return 0
        self.clear(organization_id)
        try:
            org_uuid = uuid.UUID(str(organization_id))
        except Exception:
            return 0
        res = await db.execute(
            delete(McpTelemetryEventRow)
            .where(McpTelemetryEventRow.organization_id == org_uuid)
            .returning(McpTelemetryEventRow.id)
        )
        deleted_ids = res.scalars().all()
        await db.commit()
        return len(deleted_ids)


mcp_telemetry_service = MCPTelemetryService()
