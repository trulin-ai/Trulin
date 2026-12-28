import base64
import hashlib
import json
import os
import uuid
from typing import Any, Sequence

import httpx
from app.core.outbound_security import create_pinned_http_client
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import SourceFamily, SourceIntent
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.ingestion.base import DiscoveredAsset, RawSourceAsset, SyncMode
from app.ingestion.connectors.base import BaseConnector
from app.ingestion.document_ingestion import DocumentIngestionService
from app.schemas.document import DocumentCreate


def sanitize_github_repo(repo: str) -> str:
    """Sanitizes raw GitHub inputs (HTTPS URLs, SSH clone URLs, .git suffix) into 'owner/repo' format."""
    if not repo:
        return "demo-org/security-standards"
    r = repo.strip()
    if r.startswith("git@github.com:"):
        r = r[len("git@github.com:"):]
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if r.startswith(prefix):
            r = r[len(prefix):]
    r = r.strip("/")
    if r.endswith(".git"):
        r = r[:-4]
    parts = [p for p in r.split("/") if p]
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return r or "demo-org/security-standards"


class GitHubConnector(BaseConnector):
    """Syncs live markdown policies, architecture guides, and repository documentation directly from GitHub.
    
    Features rate-limit immunity via Git Trees single-call indexing, Raw GitHub CDN fast-fetching,
    and automatic candidate fallback probing for governance/policy documents.
    """

    # Common policy/governance paths probed when unauthenticated rate limits hit api.github.com
    COMMON_PROBE_PATHS = [
        "docs/secops_mandate_v2.md",
        "docs/secops_mandate_v1.md",
        "docs/api_deprecation_policy_v1_2.md",
        "README.md",
        "readme.md",
        "docs/security_policy.md",
        "docs/security.md",
        "docs/architecture.md",
        "docs/governance.md",
        "policies/security_policy.md",
        "policies/compliance.md",
        "SECURITY.md",
    ]

    def __init__(
        self,
        session: AsyncSession,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        repo: str = "demo-org/security-standards",
        branch: str | None = None,
        token: str | None = None,
        paths: list[str] | None = None,
        owner_id: uuid.UUID | None = None,
        scope_config: dict[str, Any] | None = None,
        source_intent: SourceIntent | None = None,
        **kwargs,
    ):
        super().__init__(
            session,
            organization_id,
            source_id,
            owner_id=owner_id,
            scope_config=scope_config,
            source_intent=source_intent,
        )
        self.repo = sanitize_github_repo(repo)
        self.branch = branch.strip() if branch and branch.strip() else None
        # Never fall back to ambient process environment tokens for tenant-scoped sources.
        self.token = (token or "").strip()
        self.scope_config = scope_config or {}
        self.last_sync_meta: dict[str, Any] = {"inventory_complete": False, "warnings": [], "errors": [], "next_cursor": None}
        self.paths = paths or ["", "docs", "policies", ".github"]
        self.ingestion_service = DocumentIngestionService(session)

    @property
    def source_family(self) -> SourceFamily:
        return SourceFamily.DOCUMENT

    @property
    def source_intent(self) -> SourceIntent:
        return self._source_intent or SourceIntent.GOVERNANCE_POLICY

    @property
    def capabilities(self) -> dict[str, Any]:
        return {
            "supports_incremental": True,
            "supports_cdc": False,
            "supports_schema_discovery": True,
            "supports_granular_selection": True,
            "supports_snapshots": True,
            "pagination_type": "cursor",
            "native_identifier_field": "commit_sha",
        }

    def _resolve_selected_assets(self, override: list[str] | None = None) -> set[str] | None:
        """
        Distinguish unset selection (None -> all matching files) from explicit
        empty selection (set() -> zero files, fail closed).
        """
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

    async def discover_assets(self) -> list[DiscoveredAsset]:
        """Layer 2 discovery: Discovers selectable files in the repository."""
        assets = []
        clean_repo = sanitize_github_repo(self.repo)
        active_branch = self.branch or "main"
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "Context-Trust-Layer-Validator",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}" if not self.token.startswith(("Bearer ", "token ")) else self.token

        try:
            async with create_pinned_http_client(timeout=10.0) as client:
                trees_url = f"https://api.github.com/repos/{clean_repo}/git/trees/{active_branch}?recursive=1"
                resp = await client.get(trees_url, headers=headers)
                if resp.status_code == 200:
                    tree_data = resp.json().get("tree", [])
                    for it in tree_data:
                        path = it.get("path", "")
                        if it.get("type") == "blob" and path.lower().endswith((".md", ".txt", ".json", ".yaml", ".yml")):
                            fam = (
                                SourceFamily.STRUCTURED
                                if path.lower().endswith((".json", ".yaml", ".yml"))
                                else SourceFamily.DOCUMENT
                            )
                            assets.append(
                                DiscoveredAsset(
                                    id=path,
                                    asset_id=path,
                                    name=path.split("/")[-1],
                                    asset_type="file",
                                    source_family=fam,
                                    parent_scope=path.rsplit("/", 1)[0] if "/" in path else "",
                                    is_selectable=True,
                                    metadata={"path": path, "sha": it.get("sha"), "size": it.get("size")},
                                )
                            )
        except Exception:
            pass

        if not assets:
            for p in self.COMMON_PROBE_PATHS:
                assets.append(
                    DiscoveredAsset(
                        id=p,
                        asset_id=p,
                        name=p.split("/")[-1],
                        asset_type="file",
                        source_family=SourceFamily.DOCUMENT,
                        parent_scope=p.rsplit("/", 1)[0] if "/" in p else "",
                        is_selectable=True,
                        metadata={"path": p, "probe_candidate": True},
                    )
                )

        return assets

    async def test_connection(self) -> dict[str, Any]:
        """Authenticates and verifies access to the configured GitHub repository."""
        clean_repo = sanitize_github_repo(self.repo)
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "Context-Trust-Layer-Validator",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}" if not self.token.startswith(("Bearer ", "token ")) else self.token

        try:
            async with create_pinned_http_client(timeout=10.0) as client:
                resp = await client.get(f"https://api.github.com/repos/{clean_repo}", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    default_branch = data.get("default_branch", self.branch or "main")
                    is_private = data.get("private", False)
                    return {
                        "success": True,
                        "status": "ok",
                        "message": f"Successfully authenticated and verified repository '{clean_repo}' ({'private' if is_private else 'public'}, default branch: {default_branch}).",
                        "details": {
                            "repo": clean_repo,
                            "default_branch": default_branch,
                            "is_private": is_private,
                            "stars": data.get("stargazers_count", 0),
                            "auth_mode": "authenticated" if self.token else "public",
                        },
                    }
                elif resp.status_code == 401:
                    return {
                        "success": False,
                        "status": "error",
                        "message": "GitHub authentication failed: Personal Access Token is invalid or expired.",
                        "details": {"repo": clean_repo},
                    }
                elif resp.status_code == 404:
                    # Check if unauthenticated raw readme works
                    raw_check = await client.get(f"https://raw.githubusercontent.com/{clean_repo}/{self.branch or 'main'}/README.md")
                    if raw_check.status_code == 200:
                        return {
                            "success": True,
                            "status": "ok",
                            "message": f"Verified public repository '{clean_repo}' via raw access.",
                            "details": {"repo": clean_repo, "branch": self.branch or "main"},
                        }
                    return {
                        "success": False,
                        "status": "error",
                        "message": f"GitHub repository '{clean_repo}' not found. Verify repository name and ensure token has repo access.",
                        "details": {"repo": clean_repo},
                    }
                elif resp.status_code in (403, 429):
                    # Rate limit encountered
                    raw_check = await client.get(f"https://raw.githubusercontent.com/{clean_repo}/{self.branch or 'main'}/README.md")
                    if raw_check.status_code == 200:
                        return {
                            "success": True,
                            "status": "warning",
                            "message": f"Repository '{clean_repo}' verified via CDN (API rate-limited). Provide Personal Access Token for full API features.",
                            "details": {"repo": clean_repo},
                        }
                    return {
                        "success": False,
                        "status": "error",
                        "message": "GitHub API rate limit exceeded. Please configure a valid Personal Access Token.",
                        "details": {"repo": clean_repo},
                    }
                else:
                    return {
                        "success": False,
                        "status": "error",
                        "message": f"GitHub API returned HTTP {resp.status_code}: {resp.text[:200]}",
                        "details": {"repo": clean_repo, "status_code": resp.status_code},
                    }
        except httpx.TimeoutException:
            return {
                "success": False,
                "status": "error",
                "message": "Connection to GitHub API timed out (10s limit exceeded).",
                "details": {"repo": clean_repo},
            }
        except Exception as e:
            return {
                "success": False,
                "status": "error",
                "message": f"GitHub connection error: {str(e)}",
                "details": {"repo": clean_repo},
            }

    @staticmethod
    async def discover_repositories(token: str | None = None, owner: str | None = None) -> list[dict[str, Any]]:
        """Discovers accessible repositories via GitHub API."""
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "Context-Trust-Layer-Validator",
        }
        if token:
            clean_token = token.strip()
            headers["Authorization"] = f"Bearer {clean_token}" if not clean_token.startswith(("Bearer ", "token ")) else clean_token

        async with create_pinned_http_client(timeout=12.0) as client:
            if owner and owner.strip():
                clean_owner = owner.strip()
                # Try org repos first then user repos
                url = f"https://api.github.com/orgs/{clean_owner}/repos?per_page=50&sort=updated"
                resp = await client.get(url, headers=headers)
                if resp.status_code != 200:
                    url = f"https://api.github.com/users/{clean_owner}/repos?per_page=50&sort=updated"
                    resp = await client.get(url, headers=headers)
            else:
                url = "https://api.github.com/user/repos?per_page=50&sort=updated" if token else ""

            if not url:
                return []

            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                repos = resp.json()
                if isinstance(repos, list):
                    return [
                        {
                            "name": r.get("name"),
                            "full_name": r.get("full_name"),
                            "default_branch": r.get("default_branch", "main"),
                            "private": r.get("private", False),
                            "description": r.get("description", ""),
                        }
                        for r in repos
                    ]
            return []

    async def ingest_markdown(
        self,
        title: str,
        content: str,
        file_path: str,
        commit_sha: str = "HEAD",
        author: str = "GitHub Contributor",
    ) -> tuple[Document, DocumentVersion]:
        doc_in = DocumentCreate(
            organization_id=self.organization_id,
            source_id=self.source_id,
            owner_id=self.owner_id,
            title=title.replace("\x00", "").strip(),
            content=content.replace("\x00", "").strip(),
            document_type="policy",
            external_id=f"github://{self.repo}/{file_path}",
            metadata={
                "repo": self.repo,
                "branch": self.branch or "default",
                "file_path": file_path,
                "commit_sha": commit_sha,
                "author": author,
                "connector": "github",
                "owner_id": str(self.owner_id) if self.owner_id else None,
            },
        )
        doc, version, _, is_changed = await self.ingestion_service.ingest_document_with_dedup(doc_in)
        return doc, version

    async def sync(self) -> Sequence[tuple[Document, DocumentVersion]]:
        """Syncs live markdown documentation and security guidelines from GitHub repository."""
        try:
            return await self._sync_github()
        except Exception as err:
            raise RuntimeError(f"GitHub Sync Failed for '{self.repo}': {str(err)}")

    async def _sync_github(self) -> list[tuple[Document, DocumentVersion]]:
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "Context-Trust-Layer-Ingestion-Bot",
        }
        if self.token:
            auth_header = f"Bearer {self.token}" if not self.token.startswith(("Bearer ", "token ")) else self.token
            headers["Authorization"] = auth_header

        async with create_pinned_http_client(timeout=25.0) as client:
            # 1. Inspect repository metadata
            repo_url = f"https://api.github.com/repos/{self.repo}"
            repo_resp = await client.get(repo_url, headers=headers)

            if repo_resp.status_code == 401:
                raise RuntimeError(f"GitHub authentication failed (HTTP 401) for repository '{self.repo}'.")
            if repo_resp.status_code == 403:
                raise RuntimeError(f"GitHub access forbidden or rate-limited (HTTP 403) for repository '{self.repo}'.")
            if repo_resp.status_code == 429:
                raise RuntimeError(f"GitHub API rate limit exceeded (HTTP 429) for repository '{self.repo}'.")
            if repo_resp.status_code == 404:
                raise RuntimeError(f"GitHub repository '{self.repo}' not found or inaccessible.")
            if repo_resp.status_code != 200:
                raise RuntimeError(f"GitHub API returned HTTP {repo_resp.status_code} for repository '{self.repo}'.")

            active_branch = self.branch
            raw_data = repo_resp.json()
            if isinstance(raw_data, dict) and not active_branch:
                active_branch = raw_data.get("default_branch", "main")
            if not active_branch:
                active_branch = "main"
            self.branch = active_branch

            selected_assets = self._resolve_selected_assets()
            # Explicitly empty selection must sync 0 files and refuse authoritative deletion.
            if selected_assets is not None and len(selected_assets) == 0:
                self.last_sync_meta = {
                    "inventory_complete": False,
                    "warnings": ["Explicit empty asset selection; refusing authoritative reconciliation."],
                    "errors": [],
                    "next_cursor": None,
                }
                return []

            # 2. Single-call Git Trees API
            synced = []
            warnings: list[str] = []
            inventory_complete = True
            tree_url = f"https://api.github.com/repos/{self.repo}/git/trees/{active_branch}?recursive=1"
            tree_resp = await client.get(tree_url, headers=headers)
            if tree_resp.status_code != 200:
                raise RuntimeError(f"GitHub Trees API returned HTTP {tree_resp.status_code} for '{self.repo}@{active_branch}'.")

            tree_data = tree_resp.json()
            tree_truncated = bool(isinstance(tree_data, dict) and tree_data.get("truncated"))
            if tree_truncated:
                warnings.append("GitHub tree listing was truncated by the provider.")
            items = tree_data.get("tree", []) if isinstance(tree_data, dict) else []

            seen_paths: set[str] = set()
            doc_items: list[dict[str, Any]] = []
            for it in items:
                p = str(it.get("path") or "")
                if (
                    it.get("type") != "blob"
                    or not p
                    or p in seen_paths
                    or not p.lower().endswith((".md", ".txt", ".yaml", ".yml", ".json"))
                    or p.lower().endswith(("package-lock.json", ".min.json", "tsconfig.tsbuildinfo"))
                    or any(ignored in p.lower() for ignored in ("node_modules/", ".git/", "vendor/"))
                ):
                    continue
                if selected_assets is not None:
                    if p not in selected_assets and f"github://{self.repo}/{p}" not in selected_assets:
                        continue
                seen_paths.add(p)
                doc_items.append(it)

            # Deterministic ordering ensures cursor resumption never skips or repeats items.
            doc_items.sort(
                key=lambda x: (
                    0 if any(p in x.get("path", "").lower() for p in ("docs/", "policies/", "mandate", "secops", "governance"))
                    else 1 if x.get("path", "").lower().endswith(".md")
                    else 2,
                    str(x.get("path", "")),
                )
            )

            # Stable snapshot identity bound to branch, tree SHA, and selection scope.
            selection_key = sorted(selected_assets) if selected_assets is not None else ["*"]
            selection_digest = hashlib.sha256(
                json.dumps(selection_key, separators=(",", ":")).encode("utf-8")
            ).hexdigest()[:16]
            tree_sha = (
                str(tree_data.get("sha") or "").strip() if isinstance(tree_data, dict) else ""
            ) or hashlib.sha256(
                "\n".join(f"{it.get('path','')}:{it.get('sha','')}" for it in doc_items).encode("utf-8")
            ).hexdigest()
            snapshot_id = f"{active_branch}:{tree_sha}:{selection_digest}"
            expected_snapshot_count = len(doc_items)

            # Bounded, resumable traversal across repositories exceeding 50 files.
            raw_batch = self.scope_config.get("batch_size", 50)
            try:
                max_files = max(1, min(200, int(raw_batch)))
            except (TypeError, ValueError):
                max_files = 50

            prior_cp = getattr(self, "_sync_checkpoint", None)
            if not isinstance(prior_cp, dict):
                prior_cp = {}
            cont = prior_cp.get("continuation")
            start_idx = 0
            resumed_from_cursor = False
            prior_had_errors = False
            if cont is not None:
                if not isinstance(cont, dict):
                    warnings.append("Malformed GitHub continuation checkpoint; restarting traversal from beginning.")
                elif cont.get("branch") != active_branch or cont.get("snapshot_id") != snapshot_id:
                    warnings.append(
                        "GitHub repository snapshot changed since prior partial batch; restarting inventory traversal from beginning."
                    )
                else:
                    cursor_path = cont.get("last_path")
                    if isinstance(cursor_path, str) and cursor_path:
                        matched_idx = next(
                            (i for i, it in enumerate(doc_items) if it.get("path") == cursor_path),
                            None,
                        )
                        if matched_idx is not None and matched_idx + 1 < len(doc_items):
                            start_idx = matched_idx + 1
                            resumed_from_cursor = True
                            prior_had_errors = bool(cont.get("had_errors", False))
                        else:
                            warnings.append(
                                f"GitHub continuation cursor '{cursor_path}' not resumable in current tree; restarting traversal from beginning."
                            )
                    else:
                        warnings.append("Malformed GitHub continuation cursor; restarting traversal from beginning.")

            end_idx = min(len(doc_items), start_idx + max_files)
            batch_items = doc_items[start_idx:end_idx]
            has_more = end_idx < len(doc_items)

            batch_had_errors = False
            for item in batch_items:
                path = item.get("path")
                file_sha = item.get("sha", "latest")
                # Same-origin GitHub Blobs API with bearer auth (never forwarding token to raw CDN).
                blob_url = f"https://api.github.com/repos/{self.repo}/git/blobs/{file_sha}"
                raw_resp = await client.get(blob_url, headers={**headers, "Accept": "application/vnd.github.raw+json"})
                if raw_resp.status_code != 200:
                    batch_had_errors = True
                    warnings.append(f"Failed to read '{path}' (HTTP {raw_resp.status_code}).")
                    continue
                content = raw_resp.text
                clean_name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0].replace("-", " ").replace("_", " ").title()
                res = await self.ingest_markdown(
                    title=clean_name,
                    content=content,
                    file_path=path,
                    commit_sha=file_sha,
                )
                synced.append(res)

            cumulative_had_errors = prior_had_errors or batch_had_errors or tree_truncated
            next_cursor: dict[str, Any] | None = None
            clear_continuation = False
            if has_more and batch_items:
                inventory_complete = False
                last_path = str(batch_items[-1].get("path") or "")
                next_cursor = {
                    "branch": active_branch,
                    "snapshot_sha": tree_sha,
                    "selection_digest": selection_digest,
                    "snapshot_id": snapshot_id,
                    "last_path": last_path,
                    "processed": end_idx,
                    "total": expected_snapshot_count,
                    "had_errors": cumulative_had_errors,
                }
                warnings.append(
                    f"GitHub sync processed batch {start_idx + 1}-{end_idx} of {expected_snapshot_count} matching files; continuation saved."
                )
            else:
                # Terminal batch: always clear continuation atomically to prevent infinite repetition.
                clear_continuation = True
                if cumulative_had_errors:
                    inventory_complete = False
                    warnings.append(
                        f"GitHub terminal batch completed with errors or truncation across snapshot '{tree_sha[:12]}'; clearing continuation and refusing authoritative deletion."
                    )
                else:
                    inventory_complete = True

            self.last_sync_meta = {
                "inventory_complete": inventory_complete,
                "warnings": warnings,
                "errors": [],
                "next_cursor": next_cursor,
                "clear_continuation": clear_continuation,
                "snapshot_id": snapshot_id,
                "snapshot_sha": tree_sha,
                "expected_snapshot_count": expected_snapshot_count,
            }
            return synced

    async def _probe_raw_candidates(
        self,
        client: httpx.AsyncClient,
        branches: list[str],
    ) -> list[tuple[Document, DocumentVersion]]:
        """Probes known candidate policy and documentation files directly against the raw GitHub CDN."""
        synced = []
        seen_paths = set()
        
        for branch in dict.fromkeys(b for b in branches if b):
            for candidate in self.COMMON_PROBE_PATHS:
                if candidate in seen_paths:
                    continue
                raw_url = f"https://raw.githubusercontent.com/{self.repo}/{branch}/{candidate}"
                try:
                    resp = await client.get(raw_url, headers={"User-Agent": "Context-Trust-Layer-Bot"})
                    if resp.status_code == 200 and resp.text.strip():
                        seen_paths.add(candidate)
                        clean_name = candidate.rsplit("/", 1)[-1].rsplit(".", 1)[0].replace("-", " ").replace("_", " ").title()
                        res = await self.ingest_markdown(
                            title=clean_name,
                            content=resp.text,
                            file_path=candidate,
                            commit_sha="raw-cdn-head",
                        )
                        synced.append(res)
                except Exception:
                    continue
        return synced

    async def fetch_native_assets(
        self,
        selected_asset_ids: list[str] | None = None,
        sync_mode: SyncMode = SyncMode.INITIAL_FULL,
        checkpoint: dict[str, Any] | None = None,
    ) -> list[RawSourceAsset]:
        """Fetches raw markdown content, commit SHAs, and file coordinates without loss of structure."""
        native_assets: list[RawSourceAsset] = []
        headers = {"Accept": "application/vnd.github.v3+json", "User-Agent": "Context-Trust-Layer-App"}
        if self.token:
            headers["Authorization"] = f"token {self.token}"

        api_base = "https://api.github.com"
        branch = self.branch or "main"
        async with create_pinned_http_client(timeout=10.0) as client:
            try:
                # 1. Fetch latest commit SHA
                commit_sha = "HEAD"
                try:
                    c_resp = await client.get(f"{api_base}/repos/{self.repo}/commits/{branch}", headers=headers)
                    if c_resp.status_code == 200:
                        commit_sha = c_resp.json().get("sha", "HEAD")[:12]
                except Exception:
                    pass

                # Explicit empty selection returns zero native assets.
                effective_selected = self._resolve_selected_assets(selected_asset_ids)
                if effective_selected is not None and len(effective_selected) == 0:
                    return []

                # 2. Get discovered files
                discovered = await self.discover_assets()
                for asset in discovered:
                    # Robust scope matching: matches exact asset_id, repo URL, path prefix, or wildcard
                    if effective_selected is not None:
                        matched = False
                        for sel in effective_selected:
                            sel_clean = (sel or "").strip().rstrip("/")
                            if not sel_clean:
                                continue
                            if (
                                sel_clean == asset.asset_id
                                or sel_clean in (asset.asset_id or "")
                                or sanitize_github_repo(sel_clean) == self.repo
                                or (asset.metadata.get("path") and sel_clean.endswith(asset.metadata["path"]))
                            ):
                                matched = True
                                break
                        if not matched:
                            continue

                    path = asset.metadata.get("path") or asset.asset_id or asset.id or asset.name
                    file_sha = asset.metadata.get("sha")
                    if file_sha:
                        fetch_url = f"{api_base}/repos/{self.repo}/git/blobs/{file_sha}"
                        fetch_headers = {**headers, "Accept": "application/vnd.github.raw+json"}
                    elif not self.token:
                        # Unauthenticated public fallback only when no bearer token is present.
                        fetch_url = f"https://raw.githubusercontent.com/{self.repo}/{branch}/{path}"
                        fetch_headers = {"User-Agent": "Context-Trust-Layer-Bot"}
                    else:
                        continue

                    try:
                        resp = await client.get(fetch_url, headers=fetch_headers)
                        if resp.status_code == 200 and resp.text.strip():
                            native_assets.append(
                                RawSourceAsset(
                                    asset_id=asset.asset_id or asset.id or f"github://{self.repo}/{branch}/{path}",
                                    source_family=asset.source_family,
                                    native_format="markdown" if path.endswith((".md", ".markdown")) else "json",
                                    source_version=commit_sha,
                                    raw_payload=resp.text,
                                    locator_metadata={
                                        "repository": self.repo,
                                        "branch": branch,
                                        "path": path,
                                        "commit_sha": commit_sha,
                                    },
                                )
                            )
                    except Exception:
                        continue
            except Exception:
                pass
        return native_assets

