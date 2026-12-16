from enum import Enum
from typing import Dict, FrozenSet, List, Optional
from pydantic import BaseModel, Field

from app.db.enums import UserRole


class McpScope(str, Enum):
    MCP_TOOLS = "mcp:tools"
    TOKENS_MANAGE = "tokens:manage"
    PERMITS_VERIFY = "permits:verify"


VALID_MCP_SCOPES = frozenset(s.value for s in McpScope)


# Explicit UserRole -> MCP role mapping covering EVERY enum member in app.db.enums.UserRole
USER_ROLE_TO_MCP_ROLE: Dict[str, str] = {
    UserRole.ADMIN.value: "admin",
    UserRole.DATA_OWNER.value: "data_owner",
    UserRole.REVIEWER.value: "reviewer",
    UserRole.DEVELOPER.value: "developer",
    UserRole.VIEWER.value: "viewer",
    UserRole.COMPLIANCE_OFFICER.value: "compliance_officer",
    UserRole.AUDITOR.value: "auditor",
}

ROLE_PRIVILEGE_RANK = {
    "viewer": 1,
    "support": 1,
    "member": 1,
    "auditor": 1,
    "reviewer": 2,
    "developer": 2,
    "hr": 2,
    "compliance_officer": 2,
    "secops": 3,
    "finance": 3,
    "data_owner": 4,
    "curator": 4,
    "admin": 5,
    "owner": 5,
}

# Explicit grant map: which roles a caller role is allowed to mint (prevents lateral grants like secops -> finance)
ROLE_GRANT_ALLOWLIST: Dict[str, FrozenSet[str]] = {
    "admin": frozenset({
        "viewer", "support", "member", "auditor", "reviewer",
        "developer", "hr", "compliance_officer", "secops", "finance",
        "data_owner", "curator", "admin",
    }),
    "owner": frozenset({
        "viewer", "support", "member", "auditor", "reviewer",
        "developer", "hr", "compliance_officer", "secops", "finance",
        "data_owner", "curator", "admin",
    }),
    "data_owner": frozenset({"viewer", "support", "member", "auditor", "reviewer", "developer", "data_owner"}),
    "curator": frozenset({"viewer", "support", "member", "auditor", "reviewer", "developer", "curator"}),
    "secops": frozenset({"viewer", "support", "secops"}),
    "finance": frozenset({"viewer", "support", "finance"}),
}

ADMIN_CAPABLE_ROLES = frozenset({"admin"})


def is_tool_allowed_for_list(allowed_tools: List[str], requested_tool: str) -> bool:
    """Single source of truth for tool entitlement checks. Empty list denies all."""
    if not allowed_tools:
        return False
    return "*" in allowed_tools or requested_tool in allowed_tools


class McpPrincipal(BaseModel):
    """Typed, server-derived authentication principal for MCP requests."""

    token_id: str
    agent_id: str
    role: str
    effective_role: str
    simulated: bool = False
    is_platform_operator: bool = False
    organization_id: str
    workspace_id: Optional[str] = None
    allowed_tools: List[str] = Field(default_factory=list)
    scopes: List[str] = Field(default_factory=list)
    rate_limit_rpm: int = 60
    max_sse_connections: int = 3
    auth_source: str = "mcp_token"  # "mcp_token" | "ui_jwt"

    def is_org_admin(self) -> bool:
        return (self.role or "").lower() in ADMIN_CAPABLE_ROLES

    def has_scope(self, scope: str) -> bool:
        """Exact scope match only; wildcard '*' is intentionally disallowed for scopes."""
        return scope in self.scopes

    def can_use_tool(self, tool_name: str) -> bool:
        return is_tool_allowed_for_list(self.allowed_tools, tool_name)

    def can_grant_role(self, target_role: str) -> bool:
        if self.is_platform_operator:
            return target_role in ROLE_PRIVILEGE_RANK
        allowed = ROLE_GRANT_ALLOWLIST.get((self.role or "").strip().lower())
        if not allowed:
            return False
        return target_role in allowed


def apply_role_simulation(principal: McpPrincipal, simulate_role: Optional[str]) -> McpPrincipal:
    """
    Applies admin-only privilege-lowering role simulation.
    Raises PermissionError if caller is not an admin, has an unknown role, or attempts escalation.
    """
    if not simulate_role or not simulate_role.strip():
        return principal

    target = simulate_role.strip().lower()
    caller = (principal.role or "").strip().lower()

    if not principal.is_org_admin() and not principal.is_platform_operator:
        raise PermissionError("Forbidden: simulate_role requires admin role")

    caller_rank = ROLE_PRIVILEGE_RANK.get(caller)
    if caller_rank is None and not principal.is_platform_operator:
        raise PermissionError(f"Forbidden: unknown caller role '{principal.role}'")
    target_rank = ROLE_PRIVILEGE_RANK.get(target)
    if target_rank is None:
        raise ValueError(f"Unknown simulate_role '{simulate_role}'")
    if not principal.is_platform_operator and target_rank > caller_rank:
        raise PermissionError("Forbidden: simulate_role cannot escalate privileges above caller role")

    return principal.model_copy(
        update={
            "effective_role": target,
            "simulated": True,
        }
    )
