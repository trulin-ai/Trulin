import os
import uuid
from typing import Any, Sequence

import httpx
from app.core.outbound_security import create_pinned_http_client
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import EncryptionService
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.ingestion.base import DiscoveredAsset, RawSourceAsset, SourceFamily, SyncMode
from app.ingestion.connectors.base import BaseConnector
from app.ingestion.document_ingestion import DocumentIngestionService
from app.schemas.document import DocumentCreate


class JiraConnector(BaseConnector):
    """Syncs live operational rules, issues, and policies from Atlassian Jira using genuine REST APIs."""

    def __init__(
        self,
        session: AsyncSession,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        project_key: str = "OPS",
        base_url: str | None = None,
        api_token: str | None = None,
        user_email: str | None = None,
        owner_id: uuid.UUID | None = None,
        connection_config: dict[str, Any] | None = None,
        **kwargs,
    ):
        super().__init__(session, organization_id, source_id, owner_id=owner_id)
        config = connection_config or {}
        self.project_key = (config.get("project_key") or project_key or "OPS").upper().strip()
        raw_url = config.get("base_url") or config.get("url") or config.get("jiraBaseUrl") or base_url or ""
        self.base_url = raw_url.rstrip("/") if raw_url else ""
        # Never fall back to ambient process environment tokens for tenant-scoped sources.
        self.api_token = config.get("api_token") or config.get("token") or config.get("jiraToken") or api_token or kwargs.get("token") or kwargs.get("api_token") or ""
        self.user_email = config.get("user_email") or config.get("email") or user_email or kwargs.get("email") or kwargs.get("user_email") or ""
        self.scope_config = kwargs.get("scope_config") or {}
        self.last_sync_meta: dict[str, Any] = {"inventory_complete": False, "warnings": [], "errors": [], "next_cursor": None}
        self.ingestion_service = DocumentIngestionService(session)

    @property
    def capabilities(self) -> dict[str, Any]:
        return {
            "supports_incremental": False,
            "supports_cdc": False,
            "supports_schema_discovery": True,
            "supports_granular_selection": True,
            "supports_snapshots": True,
            "pagination_type": "cursor",
            "native_identifier_field": "issue_key",
        }

    def _resolve_selected_assets(self, override: list[str] | None = None) -> set[str] | None:
        """Distinguish unset selection (None) from explicit empty selection (set())."""
        if override is not None:
            raw = override
        elif "selected_assets" in self.scope_config:
            raw = self.scope_config.get("selected_assets")
        elif "selected_entities" in self.scope_config:
            raw = self.scope_config.get("selected_entities")
        else:
            return None
        if raw is None:
            return None
        if isinstance(raw, str):
            items = [x.strip() for x in raw.split(",") if x.strip()]
        elif isinstance(raw, (list, tuple, set)):
            items = [str(x).strip() for x in raw if str(x).strip()]
        else:
            return set()
        if "*" in items:
            return None
        return set(items)

    def _issue_matches_selection(self, key: str, selected: set[str] | None) -> bool:
        if selected is None:
            return True
        if not selected:
            return False
        candidates = {
            key,
            f"jira://{self.project_key}",
            f"jira://{self.project_key}/{key}",
            f"jira://{self.project_key}/issue/{key}",
            self.project_key,
        }
        return any(s in candidates for s in selected)

    async def _paginate_jira_issues(
        self,
        client: httpx.AsyncClient,
        valid_url: str,
        auth: tuple[str, str],
        headers: dict[str, str],
        *,
        max_pages: int = 20,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], bool, list[str], dict[str, Any] | None]:
        """
        Paginate Jira Cloud /rest/api/3/search/jql supporting both nextPageToken/isLast
        and legacy startAt/total pagination while detecting repeated or malformed cursors.
        """
        jql = f"project = '{self.project_key}' ORDER BY updated DESC"
        all_issues: list[dict[str, Any]] = []
        warnings: list[str] = []
        inventory_complete = True
        next_cursor: dict[str, Any] | None = None

        seen_tokens: set[str] = set()
        next_page_token: str | None = None
        start_at = 0
        use_token_mode: bool | None = None

        for page_idx in range(max_pages):
            params: dict[str, Any] = {
                "jql": jql,
                "maxResults": str(page_size),
                "fields": "summary,description,status,creator,updated",
            }
            if use_token_mode is True and next_page_token:
                params["nextPageToken"] = next_page_token
            elif use_token_mode is False:
                params["startAt"] = str(start_at)

            resp = await client.get(f"{valid_url}/rest/api/3/search/jql", params=params, auth=auth, headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"Jira API returned HTTP {resp.status_code}: {resp.text[:200]}")

            data = resp.json()
            if not isinstance(data, dict):
                inventory_complete = False
                warnings.append("Jira search response was not a JSON object.")
                break

            issues = data.get("issues", [])
            if not isinstance(issues, list):
                inventory_complete = False
                warnings.append("Jira search response 'issues' field was malformed.")
                break
            all_issues.extend(issues)

            # Mode 1: Jira Cloud v3 cursor pagination (nextPageToken / isLast)
            if "nextPageToken" in data or "isLast" in data:
                use_token_mode = True
                if data.get("isLast") is True:
                    break
                raw_token = data.get("nextPageToken")
                if raw_token is None or raw_token == "":
                    if data.get("isLast") is False:
                        inventory_complete = False
                        warnings.append("Jira reported isLast=false without a nextPageToken.")
                    break
                if not isinstance(raw_token, str):
                    inventory_complete = False
                    warnings.append("Jira returned a malformed non-string nextPageToken.")
                    break
                if raw_token in seen_tokens:
                    inventory_complete = False
                    warnings.append("Jira pagination stopped after detecting a repeated nextPageToken.")
                    break
                seen_tokens.add(raw_token)
                next_page_token = raw_token
                if page_idx + 1 >= max_pages:
                    inventory_complete = False
                    next_cursor = {"mode": "token", "nextPageToken": next_page_token}
                    warnings.append(f"Jira pagination cap ({max_pages} pages) reached.")
                    break
                continue

            # Mode 2: Legacy offset pagination (startAt / total)
            total = data.get("total")
            if isinstance(total, int) and not isinstance(total, bool):
                use_token_mode = False
                batch_len = len(issues)
                next_start = start_at + batch_len
                if batch_len == 0:
                    if next_start < total:
                        inventory_complete = False
                        warnings.append(f"Jira returned empty page at startAt={start_at} before total={total}.")
                    break
                if next_start >= total:
                    break
                if next_start <= start_at:
                    inventory_complete = False
                    warnings.append("Jira offset pagination failed to advance startAt.")
                    break
                start_at = next_start
                if page_idx + 1 >= max_pages:
                    inventory_complete = False
                    next_cursor = {"mode": "offset", "startAt": start_at}
                    warnings.append(f"Jira pagination cap ({max_pages} pages) reached.")
                    break
                continue

            # No pagination metadata present: treat single page as complete only if fewer than page_size.
            if len(issues) >= page_size:
                inventory_complete = False
                warnings.append("Jira response hit maxResults without pagination metadata; refusing authoritative reconciliation.")
            break

        return all_issues, inventory_complete, warnings, next_cursor

    async def test_connection(self) -> dict[str, Any]:
        """Verifies authentication, site reachability, and project access against live Jira REST API."""
        if not self.base_url:
            return {"success": False, "status": "error", "message": "Jira base URL is required."}
        if not self.user_email or not self.api_token:
            return {"success": False, "status": "error", "message": "Jira email and API token are required."}

        try:
            valid_url = EncryptionService.validate_external_url(self.base_url)
        except ValueError as err:
            return {"success": False, "status": "error", "message": f"Invalid Jira base URL: {str(err)}"}

        auth = (self.user_email.strip(), self.api_token.strip())
        headers = {"Accept": "application/json", "User-Agent": "Context-Trust-Layer-Validator"}

        try:
            async with create_pinned_http_client(timeout=12.0) as client:
                # 1. Verify user authentication
                user_resp = await client.get(f"{valid_url}/rest/api/3/myself", auth=auth, headers=headers)
                if user_resp.status_code == 401:
                    return {
                        "success": False,
                        "status": "error",
                        "message": "Jira authentication failed: Invalid user email or API token.",
                        "details": {"base_url": valid_url, "user_email": self.user_email},
                    }
                elif user_resp.status_code == 403:
                    return {
                        "success": False,
                        "status": "error",
                        "message": "Jira access forbidden: Account does not have API access permissions.",
                        "details": {"base_url": valid_url},
                    }
                elif user_resp.status_code != 200:
                    return {
                        "success": False,
                        "status": "error",
                        "message": f"Jira server responded with HTTP {user_resp.status_code}.",
                        "details": {"base_url": valid_url, "status_code": user_resp.status_code},
                    }

                user_data = user_resp.json()
                display_name = user_data.get("displayName", self.user_email)

                # 2. Verify project existence and access
                proj_resp = await client.get(f"{valid_url}/rest/api/3/project/{self.project_key}", auth=auth, headers=headers)
                if proj_resp.status_code == 404:
                    # Attempt fallback: resolve project key from name/alias (e.g. name 'ops' has key 'KAN')
                    all_p_resp = await client.get(f"{valid_url}/rest/api/3/project", auth=auth, headers=headers)
                    if all_p_resp.status_code == 200:
                        for p in all_p_resp.json():
                            if p.get("name", "").strip().lower() == self.project_key.lower() or p.get("key", "").strip().upper() == self.project_key.upper():
                                self.project_key = p.get("key")
                                proj_resp = await client.get(f"{valid_url}/rest/api/3/project/{self.project_key}", auth=auth, headers=headers)
                                break

                if proj_resp.status_code == 404:
                    return {
                        "success": False,
                        "status": "error",
                        "message": f"Jira project '{self.project_key}' not found or access denied for user '{display_name}'.",
                        "details": {"project_key": self.project_key, "user": display_name},
                    }
                elif proj_resp.status_code != 200:
                    return {
                        "success": False,
                        "status": "error",
                        "message": f"Failed to access Jira project '{self.project_key}' (HTTP {proj_resp.status_code}).",
                        "details": {"project_key": self.project_key},
                    }

                proj_data = proj_resp.json()
                return {
                    "success": True,
                    "status": "ok",
                    "message": f"Successfully connected to Jira ({valid_url}) as '{display_name}'. Project '{proj_data.get('name', self.project_key)}' verified.",
                    "details": {
                        "base_url": valid_url,
                        "user": display_name,
                        "project_key": self.project_key,
                        "project_name": proj_data.get("name"),
                        "project_type": proj_data.get("projectTypeKey"),
                    },
                }
        except httpx.TimeoutException:
            return {
                "success": False,
                "status": "error",
                "message": f"Connection to Jira instance '{valid_url}' timed out (12s exceeded).",
                "details": {"base_url": valid_url},
            }
        except Exception as err:
            return {
                "success": False,
                "status": "error",
                "message": f"Jira connection error: {str(err)}",
                "details": {"base_url": valid_url},
            }

    @staticmethod
    async def discover_projects(base_url: str, user_email: str, api_token: str) -> list[dict[str, Any]]:
        """Discovers accessible projects on the target Jira instance."""
        if not base_url or not user_email or not api_token:
            return []
        try:
            valid_url = EncryptionService.validate_external_url(base_url.rstrip("/"))
            auth = (user_email.strip(), api_token.strip())
            headers = {"Accept": "application/json", "User-Agent": "Context-Trust-Layer-Validator"}
            async with create_pinned_http_client(timeout=12.0) as client:
                resp = await client.get(f"{valid_url}/rest/api/3/project", auth=auth, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list):
                        return [
                            {
                                "key": p.get("key"),
                                "name": p.get("name"),
                                "id": p.get("id"),
                                "project_type": p.get("projectTypeKey", "software"),
                            }
                            for p in data
                        ]
            return []
        except Exception:
            return []

    async def ingest_issue(
        self,
        title: str,
        content: str,
        issue_key: str,
        status: str = "Resolved",
        author: str = "Jira Admin",
    ) -> tuple[Document, DocumentVersion]:
        doc_in = DocumentCreate(
            organization_id=self.organization_id,
            source_id=self.source_id,
            owner_id=self.owner_id,
            title=title.replace("\x00", "").strip(),
            content=content.replace("\x00", "").strip(),
            document_type="issue",
            external_id=f"jira://{self.project_key}/{issue_key}",
            metadata={
                "project": self.project_key,
                "issue_key": issue_key,
                "status": status,
                "author": author,
                "connector": "jira",
                "owner_id": str(self.owner_id) if self.owner_id else None,
            },
        )
        doc, version, _, is_changed = await self.ingestion_service.ingest_document_with_dedup(doc_in)
        return doc, version

    async def sync(self) -> Sequence[tuple[Document, DocumentVersion]]:
        """Syncs live operational rules, tickets, and policies from Jira project."""
        if not self.base_url or not self.api_token or not self.user_email:
            raise RuntimeError(
                f"Jira Connector requires 'base_url', 'user_email', and 'api_token' for live synchronization. "
                f"Missing configuration for project '{self.project_key}'."
            )
        return await self._sync_live_jira()

    async def _sync_live_jira(self) -> list[tuple[Document, DocumentVersion]]:
        selected = self._resolve_selected_assets()
        if selected is not None and len(selected) == 0:
            self.last_sync_meta = {
                "inventory_complete": False,
                "warnings": ["Explicit empty asset selection; refusing authoritative reconciliation."],
                "errors": [],
                "next_cursor": None,
            }
            return []

        synced = []
        valid_url = EncryptionService.validate_external_url(self.base_url)
        auth = (self.user_email.strip(), self.api_token.strip())
        headers = {"Accept": "application/json", "User-Agent": "Context-Trust-Layer-Ingestion"}

        async with create_pinned_http_client(timeout=25.0) as client:
            chk = await client.get(f"{valid_url}/rest/api/3/project/{self.project_key}", auth=auth, headers=headers)
            if chk.status_code == 404:
                all_p_resp = await client.get(f"{valid_url}/rest/api/3/project", auth=auth, headers=headers)
                if all_p_resp.status_code == 200:
                    for p in all_p_resp.json():
                        if p.get("name", "").strip().lower() == self.project_key.lower() or p.get("key", "").strip().upper() == self.project_key.upper():
                            self.project_key = p.get("key")
                            break

            issues, inventory_complete, warnings, next_cursor = await self._paginate_jira_issues(
                client, valid_url, auth, headers
            )
            seen_keys: set[str] = set()
            for issue in issues:
                key = str(issue.get("key") or "")
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                if not self._issue_matches_selection(key, selected):
                    continue
                fields = issue.get("fields", {})
                summary = fields.get("summary", f"Jira {key}")
                status_name = fields.get("status", {}).get("name", "Active")
                creator_name = fields.get("creator", {}).get("displayName", "Jira User")

                # Handle Atlassian Document Format (ADF) or string description
                raw_desc = fields.get("description", "")
                desc_text = self._extract_adf_text(raw_desc)

                content = (
                    f"# Jira Issue: {summary}\n\n"
                    f"**Key**: `{key}` | **Status**: `{status_name}` | **Project**: `{self.project_key}`\n\n"
                    f"**Reporter/Creator**: {creator_name}\n\n"
                    f"## Description & Policy Details\n\n{desc_text or 'No description provided.'}"
                )
                res = await self.ingest_issue(
                    title=f"[{key}] {summary}",
                    content=content,
                    issue_key=key,
                    status=status_name,
                    author=creator_name,
                )
                synced.append(res)

            self.last_sync_meta = {
                "inventory_complete": inventory_complete,
                "warnings": warnings,
                "errors": [],
                "next_cursor": next_cursor,
            }

        return synced

    async def discover_assets(self) -> list[DiscoveredAsset]:
        """Discovers Jira projects and active issue types as DiscoveredAssets."""
        assets: list[DiscoveredAsset] = []
        if not self.base_url or not self.user_email or not self.api_token:
            return assets

        url = f"{self.base_url}/rest/api/3/project/{self.project_key}"
        auth = (self.user_email, self.api_token)
        headers = {"Accept": "application/json", "User-Agent": "Context-Trust-Layer-Discovery"}

        async with create_pinned_http_client(timeout=10.0) as client:
            try:
                resp = await client.get(url, auth=auth, headers=headers)
                if resp.status_code == 200:
                    proj = resp.json()
                    assets.append(
                        DiscoveredAsset(
                            asset_id=f"jira://{self.project_key}",
                            name=f"{proj.get('name', self.project_key)} ({self.project_key})",
                            asset_type="project",
                            source_family=SourceFamily.CONVERSATION,
                            metadata={"project_key": self.project_key, "project_id": proj.get("id")},
                        )
                    )
                    for itype in proj.get("issueTypes", []):
                        assets.append(
                            DiscoveredAsset(
                                asset_id=f"jira://{self.project_key}/type/{itype.get('id')}",
                                name=itype.get("name", "Issue Type"),
                                asset_type="issue_type",
                                source_family=SourceFamily.CONVERSATION,
                                parent_id=f"jira://{self.project_key}",
                                metadata={"type_id": itype.get("id"), "subtask": itype.get("subtask")},
                            )
                        )
            except Exception:
                pass
        return assets

    async def fetch_native_assets(
        self,
        selected_asset_ids: list[str] | None = None,
        sync_mode: SyncMode = SyncMode.INITIAL_FULL,
        checkpoint: dict[str, Any] | None = None,
    ) -> list[RawSourceAsset]:
        """Fetches native Jira issues with pagination, selection filtering, and full metadata."""
        native_assets: list[RawSourceAsset] = []
        if not self.base_url or not self.user_email or not self.api_token:
            return native_assets

        selected = self._resolve_selected_assets(selected_asset_ids)
        if selected is not None and len(selected) == 0:
            return []

        valid_url = EncryptionService.validate_external_url(self.base_url)
        auth = (self.user_email.strip(), self.api_token.strip())
        headers = {"Accept": "application/json", "User-Agent": "Context-Trust-Layer-Ingestion"}

        async with create_pinned_http_client(timeout=25.0) as client:
            try:
                issues, _, _, _ = await self._paginate_jira_issues(client, valid_url, auth, headers)
                seen_keys: set[str] = set()
                for issue in issues:
                    key = str(issue.get("key") or "")
                    if not key or key in seen_keys:
                        continue
                    seen_keys.add(key)
                    if not self._issue_matches_selection(key, selected):
                        continue
                    asset_id = f"jira://{self.project_key}/issue/{key}"
                    fields = issue.get("fields", {})
                    native_assets.append(
                        RawSourceAsset(
                            asset_id=asset_id,
                            source_family=SourceFamily.CONVERSATION,
                            native_format="jira_issue",
                            source_version=str(fields.get("updated") or "1"),
                            raw_payload=issue,
                            locator_metadata={
                                "project_key": self.project_key,
                                "issue_key": key,
                                "status": fields.get("status", {}).get("name"),
                                "author": fields.get("creator", {}).get("displayName"),
                            },
                        )
                    )
            except Exception:
                pass
        return native_assets

    def _extract_adf_text(self, adf_node: Any) -> str:
        """Recursively extracts plain text from Atlassian Document Format structure."""
        if not adf_node:
            return ""
        if isinstance(adf_node, str):
            return adf_node
        if isinstance(adf_node, dict):
            text_parts = []
            if "text" in adf_node:
                text_parts.append(adf_node["text"])
            for child in adf_node.get("content", []):
                child_text = self._extract_adf_text(child)
                if child_text:
                    text_parts.append(child_text)
            return "\n".join(text_parts) if adf_node.get("type") in ("paragraph", "heading") else " ".join(text_parts)
        if isinstance(adf_node, list):
            return "\n".join(self._extract_adf_text(item) for item in adf_node)
        return str(adf_node)

