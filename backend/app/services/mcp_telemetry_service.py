import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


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
        review = sum(1 for e in events if e.verdict in ("REVIEW", "REQUIRE_REVIEW"))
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


mcp_telemetry_service = MCPTelemetryService()
