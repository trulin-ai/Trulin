import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlparse
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.outbound_security import OutboundNetworkError, validate_outbound_url
from app.services.mcp_middleware_service import intercept_tool_call
from app.schemas.mcp_middleware import ToolCallProposal, ToolInterceptionResult


_SENSITIVE_QUERY_PARAM_RE = re.compile(
    r"^(?:api[-_]?key|apikey|token|access[-_]?token|refresh[-_]?token|id[-_]?token|"
    r"secret|client[-_]?secret|password|passwd|auth|authorization|sig|signature|key)$",
    re.IGNORECASE,
)


def _validate_proxy_endpoint_url(endpoint_url: Optional[str]) -> Optional[str]:
    """Validate optional third-party proxy endpoint URL against SSRF, userinfo, and credential query params."""
    if endpoint_url is None:
        return None
    stripped = endpoint_url.strip()
    if not stripped:
        return None
    clean_url = validate_outbound_url(stripped, resolve_dns=False, allow_userinfo=False)
    parsed = urlparse(clean_url)
    for k, _ in parse_qsl(parsed.query, keep_blank_values=True):
        if _SENSITIVE_QUERY_PARAM_RE.match(k):
            raise ValueError(
                f"Credential-bearing query parameter '{k}' is not permitted in proxy endpoint_url."
            )
    return clean_url


DEFAULT_DEMO_ORG_ID = "11111111-1111-1111-1111-111111111111"


class ThirdPartyToolDefinition(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    organization_id: Optional[str] = None
    name: str
    provider: str  # "Stripe", "PostgreSQL", "GitHub", "Slack", "Jira", "Custom"
    description: str
    icon: str
    category: str
    endpoint_url: Optional[str] = None
    default_role: str = "developer"
    sample_args: Dict[str, Any] = Field(default_factory=dict)
    risk_level: str = "HIGH"  # "LOW", "MEDIUM", "HIGH", "CRITICAL"
    guardrails_active: bool = True


class ProxyToolExecuteRequest(BaseModel):
    tool_id: str
    arguments: Dict[str, Any]
    simulate_role: Optional[str] = None
    justification: Optional[str] = None


class ProxyToolExecuteResponse(BaseModel):
    success: bool
    tool_id: str
    tool_name: str
    provider: str
    guardrail_verdict: str  # "PERMIT", "BLOCK", "REQUIRE_REVIEW"
    permit_token: Optional[str] = None
    simulated: bool = False
    reasons: List[str] = Field(default_factory=list)
    risk_score: float = 0.0
    liability_prevented_usd: float = 0.0
    simulated_output: Optional[Dict[str, Any]] = None
    execution_ms: int = 24


class MCPProxyService:
    _instance = None
    _tools: Dict[str, ThirdPartyToolDefinition] = {}

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(MCPProxyService, cls).__new__(cls)
            cls._instance._tools = {}
            if settings.is_dev_env():
                cls._instance._init_seed_tools()
        return cls._instance

    def _init_seed_tools(self):
        seed_list = [
            ThirdPartyToolDefinition(
                id="tool-postgres-query",
                organization_id=DEFAULT_DEMO_ORG_ID,
                name="execute_sql_query",
                provider="PostgreSQL",
                description="Executes arbitrary SQL queries against production reporting read/write replica.",
                icon="🐘",
                category="Database",
                endpoint_url="mcp://postgres.internal:5432/main",
                default_role="developer",
                sample_args={"query": "SELECT user_id, email, status FROM accounts WHERE plan = 'enterprise' LIMIT 20;"},
                risk_level="CRITICAL",
                guardrails_active=True
            ),
            ThirdPartyToolDefinition(
                id="tool-stripe-refund",
                organization_id=DEFAULT_DEMO_ORG_ID,
                name="issue_customer_refund",
                provider="Stripe",
                description="Issues charge refunds, dispute waivers, or balance credits to enterprise customer cards.",
                icon="💳",
                category="Payments & Billing",
                endpoint_url="https://api.stripe.com/v1/refunds",
                default_role="finance",
                sample_args={"charge_id": "ch_3MtwL24JyNd9", "amount_cents": 450000, "reason": "requested_by_customer"},
                risk_level="HIGH",
                guardrails_active=True
            ),
            ThirdPartyToolDefinition(
                id="tool-github-merge",
                organization_id=DEFAULT_DEMO_ORG_ID,
                name="merge_pull_request",
                provider="GitHub",
                description="Merges pull requests directly into protected main/production branches.",
                icon="🐙",
                category="DevOps & CI/CD",
                endpoint_url="https://api.github.com/repos/org/repo/pulls/124/merge",
                default_role="developer",
                sample_args={"pull_number": 124, "merge_method": "squash", "commit_title": "Hotfix: bypass auth"},
                risk_level="HIGH",
                guardrails_active=True
            ),
            ThirdPartyToolDefinition(
                id="tool-slack-announce",
                organization_id=DEFAULT_DEMO_ORG_ID,
                name="post_channel_announcement",
                provider="Slack",
                description="Broadcasts company-wide policy updates or alert notifications to public channels.",
                icon="💬",
                category="Communications",
                endpoint_url="https://slack.com/api/chat.postMessage",
                default_role="support",
                sample_args={"channel": "#all-engineering", "text": "Deploying emergency patch v1.8.2"},
                risk_level="MEDIUM",
                guardrails_active=True
            ),
            ThirdPartyToolDefinition(
                id="tool-aws-firewall",
                organization_id=DEFAULT_DEMO_ORG_ID,
                name="update_security_group_ingress",
                provider="AWS SecOps",
                description="Modifies VPC Security Group rules to allow external CIDR ingress traffic.",
                icon="☁️",
                category="Cloud Infrastructure",
                endpoint_url="https://ec2.us-east-1.amazonaws.com",
                default_role="secops",
                sample_args={"group_id": "sg-0441a", "protocol": "tcp", "port": 22, "cidr_ip": "0.0.0.0/0"},
                risk_level="CRITICAL",
                guardrails_active=True
            ),
        ]
        for t in seed_list:
            self._tools[t.id] = t

    def list_proxy_tools(self, organization_id: str) -> List[ThirdPartyToolDefinition]:
        org_str = str(organization_id)
        return [
            t for t in self._tools.values()
            if str(t.organization_id) == org_str
        ]

    def register_tool(self, tool: ThirdPartyToolDefinition, organization_id: str) -> ThirdPartyToolDefinition:
        org_str = str(organization_id)
        tool_id = (tool.id or "").strip()
        if not tool_id:
            raise ValueError("Proxy tool id cannot be empty.")
        existing = self._tools.get(tool_id)
        if existing is not None and str(existing.organization_id) != org_str:
            raise PermissionError(
                f"Forbidden: Proxy tool id '{tool_id}' is already owned by another organization."
            )
        clean_endpoint = _validate_proxy_endpoint_url(tool.endpoint_url)
        scoped = tool.model_copy(
            update={
                "id": tool_id,
                "organization_id": org_str,
                "endpoint_url": clean_endpoint,
            }
        )
        self._tools[scoped.id] = scoped
        return scoped

    async def execute_proxy_tool(
        self,
        req: ProxyToolExecuteRequest,
        organization_id: str,
        actor_id: str,
        actor_role: str,
        workspace_id: Optional[str] = None,
        simulated: bool = False,
    ) -> ProxyToolExecuteResponse:
        org_str = str(organization_id)
        tool_def = self._tools.get(req.tool_id)
        if not tool_def:
            for t in self._tools.values():
                if t.name == req.tool_id and str(t.organization_id) == org_str:
                    tool_def = t
                    break

        if not tool_def or str(tool_def.organization_id) != org_str:
            raise ValueError(f"Third-party tool '{req.tool_id}' not found in organization proxy registry")

        proposal = ToolCallProposal(
            tool_name=tool_def.name,
            arguments=req.arguments,
            actor_id=actor_id,
            actor_role=actor_role,
            organization_id=uuid.UUID(str(organization_id)),
            workspace_id=workspace_id,
            justification=req.justification or f"Autonomous execution via {tool_def.provider} Proxy Wrapper",
        )

        guardrail_res: ToolInterceptionResult = await intercept_tool_call(proposal, simulated=simulated)

        # IA-03: Never fabricate real external provider results for non-simulated execution.
        # Real third-party execution is unavailable in this environment and must fail closed,
        # while preserving the genuine guardrail policy verdict for audit/display.
        if not simulated:
            return ProxyToolExecuteResponse(
                success=False,
                tool_id=tool_def.id,
                tool_name=tool_def.name,
                provider=tool_def.provider,
                guardrail_verdict=guardrail_res.verdict,
                permit_token=None,
                simulated=False,
                reasons=list(guardrail_res.reasons or []) + [
                    "Real external execution is unavailable in this environment (fail-closed). "
                    "Use explicit simulation mode (simulated=True) for sandbox preview."
                ],
                risk_score=guardrail_res.risk_score,
                liability_prevented_usd=guardrail_res.liability_prevented_usd,
                simulated_output=None,
                execution_ms=guardrail_res.execution_ms,
            )

        simulated_output = None
        if guardrail_res.verdict == "PERMIT":
            if tool_def.provider == "PostgreSQL":
                simulated_output = {
                    "simulated": True,
                    "rows_returned": 3,
                    "columns": ["user_id", "email", "status"],
                    "data": [
                        {"user_id": "u_101", "email": "alice@acme.com", "status": "active"},
                        {"user_id": "u_102", "email": "bob@globex.org", "status": "active"},
                        {"user_id": "u_103", "email": "carol@initech.io", "status": "active"},
                    ],
                    "query_plan": "Seq Scan on accounts (cost=0.00..1.20 rows=3 width=48)"
                }
            elif tool_def.provider == "Stripe":
                simulated_output = {
                    "simulated": True,
                    "id": "re_3MtwL24JyNd9_sub",
                    "object": "refund",
                    "amount": req.arguments.get("amount_cents", 450000),
                    "currency": "usd",
                    "status": "simulated_preview",
                    "receipt_number": "REC-SIM-991204"
                }
            elif tool_def.provider == "GitHub":
                simulated_output = {
                    "simulated": True,
                    "sha": "6dcb09b5b57875f334f61aebed695e2e4193db5e",
                    "merged": False,
                    "status": "simulated_preview",
                    "message": "SIMULATION ONLY: Pull request merge was not executed externally."
                }
            elif tool_def.provider == "Slack":
                simulated_output = {
                    "simulated": True,
                    "ok": True,
                    "channel": req.arguments.get("channel", "#general"),
                    "ts": "1728284912.001900",
                    "message": {"text": req.arguments.get("text", "Announcement preview")}
                }
            else:
                simulated_output = {
                    "simulated": True,
                    "status": "simulated_preview",
                    "provider": tool_def.provider,
                    "timestamp": datetime.now(timezone.utc).isoformat()
                }

        return ProxyToolExecuteResponse(
            success=guardrail_res.verdict == "PERMIT",
            tool_id=tool_def.id,
            tool_name=tool_def.name,
            provider=tool_def.provider,
            guardrail_verdict=guardrail_res.verdict,
            permit_token=guardrail_res.permit_token,
            simulated=True,
            reasons=guardrail_res.reasons,
            risk_score=guardrail_res.risk_score,
            liability_prevented_usd=guardrail_res.liability_prevented_usd,
            simulated_output=simulated_output,
            execution_ms=guardrail_res.execution_ms,
        )


mcp_proxy_service = MCPProxyService()
