"""Orchestrates secure, durable, idempotent synchronization between connectors and the Context Trust Layer."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.encryption import CredentialDecryptionError, EncryptionService
from app.core.outbound_security import OutboundNetworkError
from app.db.enums import ClaimStatus, OrganizationStatus, RecordStatus
from app.db.models.claim import Claim
from app.db.models.connector_sync_run import ConnectorAsset, ConnectorSyncEvent, ConnectorSyncRun
from app.db.models.data_source import DataSource
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.folder import Folder
from app.db.models.organization import Organization
from app.db.models.user import User
from app.db.repositories.data_source_repository import DataSourceRepository
from app.ingestion.base import DiscoveredAsset, RawSourceAsset, SyncMode
from app.ingestion.connectors.confluence_connector import ConfluenceConnector
from app.ingestion.connectors.github_connector import GitHubConnector, sanitize_github_repo
from app.ingestion.connectors.jira_connector import JiraConnector
from app.ingestion.connectors.kafka_connector import KafkaConnector
from app.ingestion.connectors.mongodb_connector import MongoDbConnector
from app.ingestion.connectors.postgres_connector import PostgresConnector
from app.ingestion.connectors.salesforce_connector import SalesforceConnector
from app.ingestion.connectors.slack_connector import SlackConnector
from app.ingestion.connectors.universal_driver import UniversalConnectorDriver
from app.services.claim_extraction_service import ClaimExtractionService
from app.services.conflict_service import ConflictService
from app.services.trust_service import TrustService

logger = logging.getLogger(__name__)

_WORKER_IDENTITY = f"{socket.gethostname()}:{os.getpid()}"
_SAFE_ERROR_CODES = {
    "Cross-tenant document returned by connector.": "cross_tenant_violation",
    "Connector document ownership mismatch.": "ownership_mismatch",
}


class SyncResult(BaseModel):
    run_id: Optional[uuid.UUID] = None
    source_id: uuid.UUID
    source_name: str
    source_type: str
    documents_synced: int
    documents_created: int = 0
    documents_updated: int = 0
    documents_skipped: int = 0
    documents_deleted: int = 0
    assets_discovered: int = 0
    assets_fetched: int = 0
    assets_deleted: int = 0
    claims_extracted: int
    conflicts_detected: int
    execution_time_ms: int = 0
    status: str = "success"
    error_code: Optional[str] = None
    synced_at: datetime
    message: str
    checkpoint: Optional[dict[str, Any]] = None


def resolve_connector_llm_policy(use_mock_llm: bool | None) -> tuple[str, bool]:
    """Server-controlled LLM selection; prohibits mock fallback outside dev/test environments."""
    configured = (getattr(settings, "connector_llm_provider", None) or settings.llm_provider or "mock").strip().lower()
    if use_mock_llm is True:
        if not settings.is_dev_env():
            raise PermissionError("Mock LLM extraction is prohibited outside development/test environments.")
        return "mock", True
    if use_mock_llm is False:
        if configured in ("mock", "rule_engine") and not settings.is_dev_env():
            raise PermissionError("A configured non-mock LLM provider is required in production.")
        return configured, configured in ("mock", "rule_engine")
    if configured in ("mock", "rule_engine"):
        if not settings.is_dev_env():
            raise PermissionError("A configured non-mock LLM provider is required in production.")
        return configured, True
    return configured, False


def _sanitize_error_classification(exc: Exception) -> tuple[str, str]:
    """Map an exception to a safe (error_code, redacted_summary) without exposing secrets."""
    raw = str(exc)
    if raw in _SAFE_ERROR_CODES:
        return _SAFE_ERROR_CODES[raw], raw
    if isinstance(exc, CredentialDecryptionError):
        return "decryption_failed", "Stored connector credentials could not be decrypted. Rotate or re-enter credentials."
    if isinstance(exc, OutboundNetworkError):
        return "network_blocked", "Outbound connector request blocked by network security policy."
    if isinstance(exc, PermissionError):
        return "permission_revoked", "Source delegation or workspace authorization is no longer valid."
    if isinstance(exc, asyncio.TimeoutError):
        return "timeout", "Connector synchronization timed out."
    lowered = raw.lower()
    if "rate limit" in lowered or "429" in lowered or "ratelimited" in lowered:
        return "rate_limited", "Provider rate limit reached. Retry after backoff."
    if "401" in lowered or "403" in lowered or "invalid_auth" in lowered or "unauthorized" in lowered or "authentication" in lowered:
        return "auth_failed", "Provider authentication or authorization failed. Verify connector credentials."
    if "not found" in lowered or "404" in lowered:
        return "resource_not_found", "Target external resource was not found or is inaccessible."
    return "provider_error", "Connector synchronization failed."


def _strict_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(f"Governance policy flag must be a boolean, got {type(value).__name__}.")


def _read_governance_policy(source: DataSource) -> dict[str, Any]:
    """Extract strictly validated connector governance settings from scope_config.governance."""
    scope = source.scope_config if isinstance(source.scope_config, dict) else {}
    gov = scope.get("governance") if isinstance(scope.get("governance"), dict) else {}
    ext_mode = str(gov.get("extraction_mode", "automatic")).lower().strip()
    if ext_mode not in ("automatic", "manual", "review_only", "disabled"):
        ext_mode = "automatic"
    conflict_mode = str(gov.get("conflict_handling", "flag_for_review")).lower().strip()
    if conflict_mode not in ("flag_for_review", "quarantine", "supersede", "skip"):
        conflict_mode = "flag_for_review"
    return {
        "auto_content_detection": _strict_bool(gov.get("auto_content_detection"), True),
        "evidence_claim_extraction": _strict_bool(gov.get("evidence_claim_extraction"), True),
        "extraction_mode": ext_mode,
        "conflict_handling": conflict_mode,
        "policy_evaluation": _strict_bool(gov.get("policy_evaluation"), True),
        "authoritative_deletion": _strict_bool(gov.get("authoritative_deletion"), False),
    }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _lease_deadline() -> datetime:
    ttl = max(60, int(getattr(settings, "connector_sync_lease_seconds", 300)))
    return _utcnow() + timedelta(seconds=ttl)


class SyncEngine:
    """Orchestrates end-to-end continuous synchronization between connectors and the Context Trust Layer."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.source_repo = DataSourceRepository(session)
        self.extraction_service = ClaimExtractionService(session)
        self.conflict_service = ConflictService(session)
        self.trust_service = TrustService(session)

    async def _record_event(
        self,
        run_id: uuid.UUID | None,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        event_type: str,
        message: str,
        *,
        level: str = "INFO",
        details: dict[str, Any] | None = None,
    ) -> None:
        if run_id is None:
            return
        safe_details = EncryptionService.redact_credentials(details or {})
        evt = ConnectorSyncEvent(
            run_id=run_id,
            organization_id=organization_id,
            source_id=source_id,
            level=level if level in ("INFO", "WARNING", "ERROR") else "INFO",
            event_type=event_type[:64],
            message=message[:1000],
            details=safe_details,
        )
        self.session.add(evt)

    def get_connector_for_source(self, source: DataSource, owner_id: uuid.UUID | None = None):
        source_type = (source.source_type or "").lower().strip()
        raw_config = dict(source.connection_config or {})

        # Decrypt stored credentials fail-closed (raises CredentialDecryptionError on failure).
        encrypted_token = raw_config.get("_encrypted_credentials")
        if encrypted_token:
            decrypted = EncryptionService.decrypt_payload(encrypted_token)
            raw_config.update(decrypted)

        effective_owner = owner_id or source.owner_id
        common_layer1 = {
            "scope_config": source.scope_config,
            "source_intent": source.source_intent,
        }

        if source_type in ("postgresql", "postgres"):
            return PostgresConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                connection_config=raw_config,
                owner_id=effective_owner,
                **common_layer1,
            )
        if source_type in ("kafka", "apache_kafka", "confluent"):
            return KafkaConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                connection_config=raw_config,
                owner_id=effective_owner,
                **common_layer1,
            )
        if source_type in ("salesforce", "sfdc", "salesforce_crm"):
            return SalesforceConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                connection_config=raw_config,
                owner_id=effective_owner,
                **common_layer1,
            )
        if source_type in ("mongodb", "mongo", "mongo_atlas", "mongodb_atlas", "mongodb_self", "documentdb", "cosmos_mongo"):
            return MongoDbConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                connection_config=raw_config,
                owner_id=effective_owner,
                **common_layer1,
            )
        if source_type in ("confluence", "wiki"):
            return ConfluenceConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                space_key=raw_config.get("space_key") or source.external_id or "POLICIES",
                base_url=raw_config.get("base_url") or raw_config.get("url") or raw_config.get("confluenceBaseUrl"),
                api_token=raw_config.get("api_token") or raw_config.get("token") or raw_config.get("confluenceToken"),
                user_email=raw_config.get("user_email") or raw_config.get("email"),
                owner_id=effective_owner,
                connection_config=raw_config,
                **common_layer1,
            )
        if source_type in ("jira", "jira_issues"):
            return JiraConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                project_key=raw_config.get("project_key") or source.external_id or "OPS",
                base_url=raw_config.get("base_url") or raw_config.get("url") or raw_config.get("jiraBaseUrl"),
                api_token=raw_config.get("api_token") or raw_config.get("token") or raw_config.get("jiraToken"),
                user_email=raw_config.get("user_email") or raw_config.get("email"),
                owner_id=effective_owner,
                connection_config=raw_config,
                **common_layer1,
            )
        if source_type in ("github", "repo", "git"):
            raw_repo = raw_config.get("repository") or raw_config.get("repo") or source.external_id or "demo-org/security-standards"
            repo_target = sanitize_github_repo(raw_repo)
            token_val = raw_config.get("access_token") or raw_config.get("token")
            return GitHubConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                repo=repo_target,
                branch=raw_config.get("branch"),
                token=token_val,
                owner_id=effective_owner,
                connection_config=raw_config,
                **common_layer1,
            )
        if source_type in ("slack", "slack_channel", "slack_workspace"):
            return SlackConnector(
                session=self.session,
                organization_id=source.organization_id,
                source_id=source.id,
                connection_config=raw_config,
                owner_id=effective_owner,
                **common_layer1,
            )
        return UniversalConnectorDriver(
            session=self.session,
            organization_id=source.organization_id,
            source_id=source.id,
            source_type=source_type,
            connection_config=raw_config,
            owner_id=effective_owner,
            **common_layer1,
        )

    async def sync_data_source(
        self,
        source_id: uuid.UUID,
        use_mock_llm: bool | None = None,
        user_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        authoritative_deletion: bool | None = None,
        expected_worker_id: str | None = None,
        expected_attempt: int | None = None,
        expected_fencing_token: int | None = None,
        expected_config_revision: int | None = None,
    ) -> SyncResult:
        """Acquire PostgreSQL advisory lock (auto-released on disconnect) and execute fenced sync."""
        from app.db.database import AsyncSessionLocal

        async with AsyncSessionLocal() as guard:
            locked = await guard.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:source, 0))"),
                {"source": "sync:" + str(source_id)},
            )
            if not locked:
                raise ValueError("Synchronization already in progress.")
            return await self._sync_owned(
                source_id=source_id,
                use_mock_llm=use_mock_llm,
                user_id=user_id,
                run_id=run_id,
                authoritative_deletion=authoritative_deletion,
                expected_worker_id=expected_worker_id,
                expected_attempt=expected_attempt,
                expected_fencing_token=expected_fencing_token,
                expected_config_revision=expected_config_revision,
            )

    async def _authorize_source(self, source: DataSource, user_id: uuid.UUID | None) -> None:
        from app.core.permissions import Permission, has_permission
        from app.core.workspace_scope import visible_workspaces

        actor = user_id or source.owner_id
        if not actor or not source.workspace_id:
            raise PermissionError("Source delegation required.")
        user = await self.session.get(User, actor, populate_existing=True)
        org = await self.session.get(Organization, source.organization_id, populate_existing=True)
        if not (
            user
            and org
            and user.organization_id == org.id
            and org.status == OrganizationStatus.ACTIVE
            and user.status == RecordStatus.ACTIVE
            and source.status == RecordStatus.ACTIVE
            and has_permission(user.role, Permission.SOURCES_MANAGE)
            and source.workspace_id in visible_workspaces(org.governance_config, user.id)
        ):
            raise PermissionError("Source delegation no longer valid.")

    async def _update_run(
        self,
        run_id: uuid.UUID | None,
        *,
        stage: str | None = None,
        status_val: str | None = None,
        heartbeat: bool = True,
        **fields: Any,
    ) -> ConnectorSyncRun | None:
        if run_id is None:
            return None
        run = await self.session.get(ConnectorSyncRun, run_id, populate_existing=True)
        if run is None:
            return None
        if stage is not None:
            run.stage = stage
        if status_val is not None:
            run.status = status_val
        if heartbeat:
            now = _utcnow()
            run.heartbeat_at = now
            run.lease_expires_at = _lease_deadline()
            run.updated_at = now
        for k, v in fields.items():
            setattr(run, k, v)
        return run

    async def _upsert_connector_asset(
        self,
        source: DataSource,
        doc: Document,
        version: DocumentVersion,
        run_id: uuid.UUID | None,
        *,
        snapshot_id: str | None = None,
    ) -> str:
        ext_asset_id = str(doc.external_id or doc.id)[:512]
        asset = await self.session.scalar(
            select(ConnectorAsset).where(
                ConnectorAsset.source_id == source.id,
                ConnectorAsset.external_asset_id == ext_asset_id,
            )
        )
        now = _utcnow()
        if asset is None:
            meta: dict[str, Any] = {"title": doc.title}
            if snapshot_id:
                meta["last_snapshot_id"] = snapshot_id
            asset = ConnectorAsset(
                organization_id=source.organization_id,
                source_id=source.id,
                external_asset_id=ext_asset_id,
                document_id=doc.id,
                asset_type=str(doc.document_type or "document")[:64],
                source_version=str(version.version_number),
                content_hash=version.content_hash,
                status="active",
                last_seen_run_id=run_id,
                last_synced_at=now,
                asset_metadata=meta,
            )
            self.session.add(asset)
        else:
            asset.document_id = doc.id
            asset.source_version = str(version.version_number)
            asset.content_hash = version.content_hash
            asset.status = "active"
            asset.last_seen_run_id = run_id
            asset.last_synced_at = now
            if snapshot_id:
                updated_meta = dict(asset.asset_metadata or {})
                updated_meta["last_snapshot_id"] = snapshot_id
                asset.asset_metadata = updated_meta
            # When an existing deleted asset reappears, reactivate its linked document under doc:<id> lock.
            if doc.status == RecordStatus.INACTIVE:
                from app.services.document_lifecycle import lock_document, locked_get
                await lock_document(self.session, doc.id)
                fresh_doc = await locked_get(self.session, Document, doc.id)
                if fresh_doc is not None and fresh_doc.status == RecordStatus.INACTIVE:
                    fresh_doc.status = RecordStatus.ACTIVE
            asset.updated_at = now
        return ext_asset_id

    async def _reconcile_authoritative_deletions(
        self,
        source: DataSource,
        seen_asset_ids: set[str],
        run_id: uuid.UUID | None,
    ) -> int:
        """Mark previously active external assets missing from a complete sync as deleted."""
        existing_assets = (
            await self.session.scalars(
                select(ConnectorAsset).where(
                    ConnectorAsset.source_id == source.id,
                    ConnectorAsset.status == "active",
                )
            )
        ).all()
        from app.services.document_lifecycle import lock_documents, locked_get
        target_doc_ids = [
            a.document_id for a in existing_assets
            if a.external_asset_id not in seen_asset_ids and a.document_id is not None
        ]
        if target_doc_ids:
            await lock_documents(self.session, target_doc_ids)

        deleted_count = 0
        now = _utcnow()
        for asset in existing_assets:
            if asset.external_asset_id in seen_asset_ids:
                continue
            asset.status = "deleted"
            asset.updated_at = now
            if asset.document_id is not None:
                doc = await locked_get(self.session, Document, asset.document_id)
                if doc is not None and doc.organization_id == source.organization_id and doc.source_id == source.id:
                    doc.status = RecordStatus.INACTIVE
                    versions = (
                        await self.session.scalars(
                            select(DocumentVersion.id).where(DocumentVersion.document_id == doc.id)
                        )
                    ).all()
                    if versions:
                        claims = (
                            await self.session.scalars(
                                select(Claim).where(
                                    Claim.document_version_id.in_(list(versions)),
                                    Claim.status.in_([ClaimStatus.ACTIVE, ClaimStatus.VERIFIED, ClaimStatus.CANDIDATE]),
                                )
                            )
                        ).all()
                        for claim in claims:
                            claim.status = ClaimStatus.SUPERSEDED
            deleted_count += 1
        if deleted_count:
            await self._record_event(
                run_id,
                source.organization_id,
                source.id,
                "DELETIONS_RECONCILED",
                f"Marked {deleted_count} removed external asset(s) as deleted.",
                details={"deleted_count": deleted_count},
            )
        return deleted_count

    async def _patch_source_runtime_state(
        self,
        source_id: uuid.UUID,
        runtime_updates: dict[str, Any],
        *,
        expected_config_revision: int | None = None,
        set_last_synced_at: datetime | None = None,
    ) -> bool:
        """Atomically merge ONLY runtime sync keys into connection_config (never overwrites credentials or disconnect)."""
        import json as _json

        sql = """
            UPDATE data_sources
            SET connection_config = COALESCE(connection_config, '{}'::jsonb) || CAST(:patch AS jsonb)
        """
        params: dict[str, Any] = {"sid": source_id, "patch": _json.dumps(runtime_updates)}
        if set_last_synced_at is not None:
            sql += ", last_synced_at = :lsa"
            params["lsa"] = set_last_synced_at
        sql += " WHERE id = :sid AND COALESCE(connection_config->>'connection_status', '') <> 'disconnected'"
        if expected_config_revision is not None:
            sql += " AND config_revision = :rev"
            params["rev"] = int(expected_config_revision)
        res = await self.session.execute(text(sql), params)
        rc = getattr(res, "rowcount", 0)
        return isinstance(rc, int) and rc > 0

    async def _verify_run_fence(
        self,
        run_id: uuid.UUID | None,
        expected_worker_id: str | None,
        expected_attempt: int | None,
        expected_fencing_token: int | None,
    ) -> str | None:
        """Return None if caller still owns the active non-cancelled run; else return reason ('fenced'|'cancelled')."""
        if run_id is None:
            return None
        run = await self.session.get(ConnectorSyncRun, run_id, populate_existing=True)
        if run is None:
            return "fenced"
        if run.cancel_requested or run.status == "CANCELLED":
            return "cancelled"
        if run.status != "RUNNING":
            return "fenced"
        if expected_worker_id is not None and run.worker_id != expected_worker_id:
            return "fenced"
        if expected_attempt is not None and int(run.attempt or 0) != int(expected_attempt):
            return "fenced"
        if expected_fencing_token is not None and int(run.fencing_token or 0) != int(expected_fencing_token):
            return "fenced"
        return None

    async def _sync_owned(
        self,
        source_id: uuid.UUID,
        use_mock_llm: bool | None = None,
        user_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        authoritative_deletion: bool | None = None,
        expected_worker_id: str | None = None,
        expected_attempt: int | None = None,
        expected_fencing_token: int | None = None,
        expected_config_revision: int | None = None,
    ) -> SyncResult:
        """Executes a fenced, authorization-revalidated delta sync cycle with safe deletion & rollback."""
        start_time = time.perf_counter()
        source = await self.source_repo.get_by_id(source_id)
        if not source:
            raise ValueError(f"Data source {source_id} not found.")

        source_id_val = source.id
        source_org_val = source.organization_id
        source_name_val = source.name
        source_type_val = source.source_type
        prior_checkpoint = dict((source.connection_config or {}).get("sync_checkpoint") or {})
        effective_rev = expected_config_revision if expected_config_revision is not None else int(getattr(source, "config_revision", 1) or 1)

        # Reject disconnected sources immediately.
        if str((source.connection_config or {}).get("connection_status") or "").lower() == "disconnected":
            exec_ms = max(1, int((time.perf_counter() - start_time) * 1000))
            await self._update_run(
                run_id,
                stage="FAILED",
                status_val="FAILED",
                heartbeat=False,
                error_code="source_disconnected",
                error_summary="Data source is disconnected.",
                execution_time_ms=exec_ms,
                completed_at=_utcnow(),
            )
            await self.session.commit()
            return SyncResult(
                run_id=run_id,
                source_id=source_id_val,
                source_name=source_name_val,
                source_type=source_type_val,
                documents_synced=0,
                claims_extracted=0,
                conflicts_detected=0,
                execution_time_ms=exec_ms,
                status="error",
                error_code="source_disconnected",
                synced_at=_utcnow(),
                message="Source is disconnected. Reconnect before synchronizing.",
            )

        # Validate actor delegation before starting (terminalize run if revoked!).
        try:
            await self._authorize_source(source, user_id)
        except PermissionError as auth_err:
            exec_ms = max(1, int((time.perf_counter() - start_time) * 1000))
            await self._update_run(
                run_id,
                stage="FAILED",
                status_val="FAILED",
                heartbeat=False,
                error_code="authorization_revoked",
                error_summary=str(auth_err),
                execution_time_ms=exec_ms,
                completed_at=_utcnow(),
            )
            await self._record_event(
                run_id, source_org_val, source_id_val, "AUTH_REVOKED",
                str(auth_err), level="ERROR",
            )
            await self.session.commit()
            return SyncResult(
                run_id=run_id,
                source_id=source_id_val,
                source_name=source_name_val,
                source_type=source_type_val,
                documents_synced=0,
                claims_extracted=0,
                conflicts_detected=0,
                execution_time_ms=exec_ms,
                status="error",
                error_code="authorization_revoked",
                synced_at=_utcnow(),
                message=str(auth_err),
            )

        # Check fencing before doing any provider work.
        fence_err = await self._verify_run_fence(run_id, expected_worker_id, expected_attempt, expected_fencing_token)
        if fence_err is not None:
            return SyncResult(
                run_id=run_id,
                source_id=source_id_val,
                source_name=source_name_val,
                source_type=source_type_val,
                documents_synced=0,
                claims_extracted=0,
                conflicts_detected=0,
                execution_time_ms=1,
                status="cancelled" if fence_err == "cancelled" else "error",
                error_code=fence_err,
                synced_at=_utcnow(),
                message=f"Run aborted before fetch ({fence_err}).",
            )

        provider_name, effective_use_mock = resolve_connector_llm_policy(use_mock_llm)
        # PQ4-D06: Unconditional fail-closed containment for MongoDB sources until
        # qualified network-layer egress controls exist. Preserves credentials and evidence.
        if (source_type_val or "").lower().strip() in (
            "mongodb", "mongo", "mongo_atlas", "mongodb_atlas", "mongodb_self", "documentdb", "cosmos_mongo",
        ):
            msg = (
                "MongoDB synchronization is temporarily contained (fail-closed) pending qualified "
                "network-layer egress controls. Existing stored credentials and synced evidence are preserved."
            )
            exec_ms = max(1, int((time.perf_counter() - start_time) * 1000))
            await self._update_run(
                run_id,
                stage="FAILED",
                status_val="FAILED",
                heartbeat=False,
                error_code="egress_unqualified",
                error_summary=msg,
                execution_time_ms=exec_ms,
                completed_at=_utcnow(),
            )
            await self._record_event(
                run_id, source_org_val, source_id_val, "EGRESS_CONTAINED", msg, level="ERROR",
            )
            await self._patch_source_runtime_state(
                source_id_val,
                {"connection_status": "blocked", "last_error": msg},
                expected_config_revision=effective_rev,
            )
            await self.session.commit()
            return SyncResult(
                run_id=run_id,
                source_id=source_id_val,
                source_name=source_name_val,
                source_type=source_type_val,
                documents_synced=0,
                claims_extracted=0,
                conflicts_detected=0,
                execution_time_ms=exec_ms,
                status="error",
                error_code="egress_unqualified",
                synced_at=_utcnow(),
                message=msg,
            )

        gov = _read_governance_policy(source)
        do_authoritative_deletion = (
            gov["authoritative_deletion"] if authoritative_deletion is None else bool(authoritative_deletion)
        )
        effective_owner = user_id or source.owner_id

        # Patch only runtime keys (never overwrite credentials or config_revision).
        await self._patch_source_runtime_state(
            source_id_val,
            {"connection_status": "syncing", "last_attempt_at": _utcnow().isoformat()},
            expected_config_revision=effective_rev,
        )
        await self._update_run(
            run_id,
            stage="FETCHING",
            status_val="RUNNING",
            worker_id=expected_worker_id or _WORKER_IDENTITY,
            extraction_provider=provider_name,
            use_mock_llm=effective_use_mock,
            checkpoint_before=prior_checkpoint,
            started_at=_utcnow(),
        )
        await self._record_event(
            run_id, source_org_val, source_id_val, "SYNC_STARTED",
            f"Synchronization started for '{source_name_val}'.",
            details={"extraction_provider": provider_name, "use_mock_llm": effective_use_mock, "config_revision": effective_rev},
        )
        await self.session.flush()
        await self.session.commit()
        await self.session.refresh(source)

        try:
            connector = self.get_connector_for_source(source, owner_id=effective_owner)
            # Supply persisted checkpoint so connectors can resume bounded inventories or run incremental delta.
            setattr(connector, "_sync_checkpoint", dict(prior_checkpoint))
            synced_docs = await connector.sync()
            documents_synced_count = len(synced_docs)
            raw_meta = getattr(connector, "last_sync_meta", None)
            sync_meta = raw_meta if isinstance(raw_meta, dict) else {}
            # Fail-closed: only True when the driver explicitly proves a complete snapshot.
            inventory_complete = bool(sync_meta.get("inventory_complete", False))
            is_incremental = bool(sync_meta.get("is_incremental", False))
            meta_warnings = list(sync_meta.get("warnings") or [])
            meta_errors = list(sync_meta.get("errors") or [])
            continuation_cursor = sync_meta.get("next_cursor")
            clear_continuation = bool(sync_meta.get("clear_continuation", False))
            snapshot_id = str(sync_meta.get("snapshot_id") or "").strip() or None
            expected_snapshot_count = sync_meta.get("expected_snapshot_count")

            # Re-verify fencing & authorization immediately after external fetch!
            fence_after_fetch = await self._verify_run_fence(run_id, expected_worker_id, expected_attempt, expected_fencing_token)
            if fence_after_fetch is not None:
                await self.session.rollback()
                if fence_after_fetch == "cancelled":
                    exec_ms = max(1, int((time.perf_counter() - start_time) * 1000))
                    await self._patch_source_runtime_state(
                        source_id_val,
                        {"connection_status": "connected"},
                        expected_config_revision=effective_rev,
                    )
                    await self._update_run(
                        run_id,
                        stage="CANCELLED",
                        status_val="CANCELLED",
                        heartbeat=False,
                        execution_time_ms=exec_ms,
                        completed_at=_utcnow(),
                    )
                    await self._record_event(
                        run_id, source_org_val, source_id_val, "SYNC_CANCELLED",
                        "Run cancelled after fetch; unpublished changes rolled back.",
                        level="WARNING",
                    )
                    await self.session.commit()
                return SyncResult(
                    run_id=run_id,
                    source_id=source_id_val,
                    source_name=source_name_val,
                    source_type=source_type_val,
                    documents_synced=0,
                    claims_extracted=0,
                    conflicts_detected=0,
                    execution_time_ms=max(1, int((time.perf_counter() - start_time) * 1000)),
                    status="cancelled" if fence_after_fetch == "cancelled" else "error",
                    error_code=fence_after_fetch,
                    synced_at=_utcnow(),
                    message=f"Sync aborted after fetch ({fence_after_fetch}); nothing published.",
                    checkpoint=prior_checkpoint,
                )

            await self._authorize_source(source, user_id)

            total_claims_extracted = 0
            total_conflicts_detected = 0
            documents_created_count = 0
            documents_updated_count = 0
            documents_skipped_count = 0
            seen_asset_ids: set[str] = set()
            cancelled = False

            if effective_use_mock:
                from app.llm.mock_provider import MockLLMProvider

                llm_provider = MockLLMProvider()
                extraction_service = ClaimExtractionService(self.session, llm_provider=llm_provider)
                conflict_service = ConflictService(self.session, llm_provider=llm_provider)
            else:
                from app.llm.factory import get_llm_provider

                llm_provider = get_llm_provider(provider_name)
                extraction_service = ClaimExtractionService(self.session, llm_provider=llm_provider)
                conflict_service = ConflictService(self.session, llm_provider=llm_provider)

            await self._update_run(
                run_id,
                stage="PROCESSING",
                documents_discovered=documents_synced_count,
                inventory_complete=inventory_complete,
            )

            should_extract = gov["auto_content_detection"] and gov["evidence_claim_extraction"] and gov["extraction_mode"] != "disabled"

            for item in synced_docs:
                fence_loop = await self._verify_run_fence(run_id, expected_worker_id, expected_attempt, expected_fencing_token)
                if fence_loop is not None:
                    await self.session.rollback()
                    if fence_loop == "cancelled":
                        cancelled = True
                        break
                    raise RuntimeError("Worker lost run lease ownership before publication.")

                if len(item) == 3:
                    doc, version, is_changed = item
                else:
                    doc, version = item[0], item[1]
                    prior_asset = await self.session.scalar(
                        select(ConnectorAsset).where(
                            ConnectorAsset.source_id == source_id_val,
                            ConnectorAsset.external_asset_id == str(doc.external_id or doc.id)[:512],
                        )
                    )
                    is_changed = prior_asset is None or prior_asset.content_hash != version.content_hash

                if doc.organization_id != source_org_val:
                    raise ValueError("Cross-tenant document returned by connector.")

                folder = await self.session.get(Folder, doc.folder_id) if doc.folder_id else None
                persisted = await self.session.get(DocumentVersion, version.id)
                if not (
                    doc.source_id == source_id_val
                    and folder
                    and folder.organization_id == source_org_val
                    and folder.workspace_id == source.workspace_id
                    and persisted
                    and persisted.document_id == doc.id
                    and persisted.is_current
                ):
                    raise ValueError("Connector document ownership mismatch.")

                await self._authorize_source(source, user_id)
                seen_asset_ids.add(
                    await self._upsert_connector_asset(source, doc, persisted, run_id, snapshot_id=snapshot_id)
                )

                if not is_changed:
                    documents_skipped_count += 1
                    continue

                if version.version_number == 1:
                    documents_created_count += 1
                else:
                    documents_updated_count += 1

                if should_extract:
                    claims = await extraction_service.extract_claims_from_version(version.id)
                    total_claims_extracted += len(claims)

                    conflict_mode = gov["conflict_handling"]
                    if conflict_mode != "skip":
                        conflicts = await conflict_service.run_conflict_detection_for_version(version.id)
                        total_conflicts_detected += len(conflicts)
                        if conflicts and conflict_mode in ("quarantine", "supersede"):
                            # LC-18: Distinguish quarantine vs supersede without weakening governance.
                            # Neither mode may silently auto-supersede existing VERIFIED claims without human approval.
                            conflicted_incoming_ids: set[uuid.UUID] = set()
                            version_claim_ids = {c.id for c in claims}
                            for cf in conflicts:
                                if cf.claim_a_id in version_claim_ids:
                                    conflicted_incoming_ids.add(cf.claim_a_id)
                                if cf.claim_b_id in version_claim_ids:
                                    conflicted_incoming_ids.add(cf.claim_b_id)
                            quarantined_count = 0
                            for claim in claims:
                                if claim.id in conflicted_incoming_ids and claim.status in (ClaimStatus.ACTIVE, ClaimStatus.CANDIDATE):
                                    claim.status = ClaimStatus.CONFLICTED
                                    quarantined_count += 1
                            if conflict_mode == "quarantine":
                                await self._record_event(
                                    run_id,
                                    source_org_val,
                                    source_id_val,
                                    "CONFLICT_QUARANTINED",
                                    f"Quarantined {quarantined_count} incoming conflicting claim(s) as CONFLICTED pending human review.",
                                    level="WARNING",
                                    details={"mode": "quarantine", "quarantined_count": quarantined_count, "conflicts": len(conflicts)},
                                )
                            else:
                                await self._record_event(
                                    run_id,
                                    source_org_val,
                                    source_id_val,
                                    "CONFLICT_SUPERSESSION_REQUIRES_REVIEW",
                                    f"Automatic supersession held for {quarantined_count} incoming conflicting claim(s); quarantined pending human approval.",
                                    level="WARNING",
                                    details={"mode": "supersede", "quarantined_count": quarantined_count, "conflicts": len(conflicts), "auto_superseded": False},
                                )

                    if gov["policy_evaluation"]:
                        await self.trust_service.calculate_for_version(version.id)

            documents_deleted_count = 0
            if cancelled:
                exec_ms = max(1, int((time.perf_counter() - start_time) * 1000))
                await self._patch_source_runtime_state(
                    source_id_val,
                    {"connection_status": "connected"},
                    expected_config_revision=effective_rev,
                )
                await self._update_run(
                    run_id,
                    stage="CANCELLED",
                    status_val="CANCELLED",
                    heartbeat=False,
                    execution_time_ms=exec_ms,
                    completed_at=_utcnow(),
                )
                await self._record_event(
                    run_id, source_org_val, source_id_val, "SYNC_CANCELLED",
                    "Synchronization stopped by cancellation request; unpublished work rolled back and checkpoint not advanced.",
                    level="WARNING",
                )
                await self.session.commit()
                return SyncResult(
                    run_id=run_id,
                    source_id=source_id_val,
                    source_name=source_name_val,
                    source_type=source_type_val,
                    documents_synced=0,
                    documents_created=0,
                    documents_updated=0,
                    documents_skipped=0,
                    claims_extracted=0,
                    conflicts_detected=0,
                    execution_time_ms=exec_ms,
                    status="cancelled",
                    synced_at=_utcnow(),
                    message=f"Sync cancelled for {source_name_val}.",
                    checkpoint=prior_checkpoint,
                )

            # Final fence & authz verification before authoritative deletion or commit.
            fence_final = await self._verify_run_fence(run_id, expected_worker_id, expected_attempt, expected_fencing_token)
            if fence_final is not None:
                await self.session.rollback()
                return SyncResult(
                    run_id=run_id,
                    source_id=source_id_val,
                    source_name=source_name_val,
                    source_type=source_type_val,
                    documents_synced=0,
                    claims_extracted=0,
                    conflicts_detected=0,
                    execution_time_ms=max(1, int((time.perf_counter() - start_time) * 1000)),
                    status="cancelled" if fence_final == "cancelled" else "error",
                    error_code=fence_final,
                    synced_at=_utcnow(),
                    message=f"Run fenced before publication ({fence_final}); changes rolled back.",
                    checkpoint=prior_checkpoint,
                )
            await self._authorize_source(source, user_id)

            # Authoritative deletion ONLY after a PROVEN complete, non-incremental, authoritative, error-free snapshot!
            is_clean_complete = inventory_complete and not meta_errors
            doc_inventory_authoritative = sync_meta.get("document_inventory_authoritative", True) is not False
            reconcile_seen_ids = set(seen_asset_ids)
            if is_clean_complete and snapshot_id:
                await self.session.flush()
                persisted_snapshot_ids = (
                    await self.session.scalars(
                        select(ConnectorAsset.external_asset_id).where(
                            ConnectorAsset.organization_id == source_org_val,
                            ConnectorAsset.source_id == source_id_val,
                            ConnectorAsset.status == "active",
                            ConnectorAsset.asset_metadata["last_snapshot_id"].astext == snapshot_id,
                        )
                    )
                ).all()
                reconcile_seen_ids.update(persisted_snapshot_ids)
                if isinstance(expected_snapshot_count, int) and len(reconcile_seen_ids) < expected_snapshot_count:
                    inventory_complete = False
                    is_clean_complete = False
                    clear_continuation = True
                    meta_warnings.append(
                        f"Accumulated snapshot inventory incomplete ({len(reconcile_seen_ids)}/{expected_snapshot_count}); refusing authoritative deletion and resetting continuation."
                    )

            if do_authoritative_deletion and is_clean_complete and not is_incremental and doc_inventory_authoritative:
                documents_deleted_count = await self._reconcile_authoritative_deletions(
                    source, reconcile_seen_ids, run_id
                )

            synced_at_ts = _utcnow()
            # Never advance freshness checkpoint when inventory is incomplete or errors occurred.
            # On resumable partial runs with a dict continuation cursor, persist ONLY the continuation
            # cursor while keeping last_synced_at untouched so the next run resumes cleanly.
            # On terminal completion or explicit clear_continuation, atomically drop stale continuation.
            if is_clean_complete:
                new_checkpoint = {
                    "last_synced_at": synced_at_ts.isoformat(),
                    "documents_count": len(reconcile_seen_ids) if snapshot_id else documents_synced_count,
                    "claims_count": total_claims_extracted,
                    "deleted_count": documents_deleted_count,
                    "run_id": str(run_id) if run_id else None,
                    "cursor": continuation_cursor,
                }
                if snapshot_id:
                    new_checkpoint["last_snapshot_id"] = snapshot_id
                final_run_status = "SUCCEEDED"
                result_status = "success"
            elif isinstance(continuation_cursor, dict) and continuation_cursor:
                new_checkpoint = dict(prior_checkpoint)
                new_checkpoint["continuation"] = continuation_cursor
                final_run_status = "PARTIAL"
                result_status = "partial"
            elif clear_continuation and "continuation" in prior_checkpoint:
                new_checkpoint = dict(prior_checkpoint)
                new_checkpoint.pop("continuation", None)
                final_run_status = "PARTIAL"
                result_status = "partial"
            else:
                new_checkpoint = prior_checkpoint
                final_run_status = "PARTIAL"
                result_status = "partial"

            runtime_patch: dict[str, Any] = {
                "connection_status": "connected",
                "discovered_items_count": len(reconcile_seen_ids) if (is_clean_complete and snapshot_id) else documents_synced_count,
                "last_error": "; ".join(meta_errors + meta_warnings)[:500] if (meta_errors or meta_warnings) else None,
            }
            if is_clean_complete:
                runtime_patch["last_successful_sync_at"] = synced_at_ts.isoformat()
                runtime_patch["sync_checkpoint"] = new_checkpoint
            elif (isinstance(continuation_cursor, dict) and continuation_cursor) or (
                clear_continuation and "continuation" in prior_checkpoint
            ):
                runtime_patch["sync_checkpoint"] = new_checkpoint

            await self._patch_source_runtime_state(
                source_id_val,
                runtime_patch,
                expected_config_revision=effective_rev,
                set_last_synced_at=synced_at_ts if is_clean_complete else None,
            )

            exec_ms = max(1, int((time.perf_counter() - start_time) * 1000))
            await self._update_run(
                run_id,
                stage="COMPLETED" if is_clean_complete else "PARTIAL",
                status_val=final_run_status,
                heartbeat=False,
                inventory_complete=inventory_complete,
                documents_discovered=documents_synced_count,
                documents_synced=documents_synced_count,
                documents_created=documents_created_count,
                documents_updated=documents_updated_count,
                documents_skipped=documents_skipped_count,
                documents_deleted=documents_deleted_count,
                claims_extracted=total_claims_extracted,
                conflicts_detected=total_conflicts_detected,
                execution_time_ms=exec_ms,
                checkpoint_after=new_checkpoint,
                completed_at=synced_at_ts,
                error_code="incomplete_inventory" if not is_clean_complete else None,
                error_summary=("; ".join(meta_errors + meta_warnings)[:500] if not is_clean_complete else None),
            )
            await self._record_event(
                run_id, source_org_val, source_id_val,
                "SYNC_SUCCEEDED" if is_clean_complete else "SYNC_PARTIAL",
                f"Synced {documents_synced_count} document(s), {total_claims_extracted} claim(s), {total_conflicts_detected} conflict(s) (complete={is_clean_complete}).",
                level="INFO" if is_clean_complete else "WARNING",
                details={
                    "created": documents_created_count,
                    "updated": documents_updated_count,
                    "skipped": documents_skipped_count,
                    "deleted": documents_deleted_count,
                    "inventory_complete": inventory_complete,
                    "warnings": meta_warnings[:5],
                    "errors": meta_errors[:5],
                    "execution_time_ms": exec_ms,
                },
            )
            await self.session.flush()
            await self.session.commit()

            if not is_clean_complete:
                msg = (
                    f"Partial sync for {source_name_val}: {documents_synced_count} documents processed; "
                    f"inventory incomplete so deletions were skipped and checkpoint was not advanced."
                )
            elif documents_skipped_count > 0 and documents_created_count == 0 and documents_updated_count == 0:
                msg = (
                    f"Instant deduplication sync for {source_name_val}: "
                    f"{documents_skipped_count} documents verified unchanged (0 new claims extracted) in {exec_ms}ms."
                )
            else:
                msg = (
                    f"Successfully synced {documents_synced_count} documents ({documents_created_count} new, "
                    f"{documents_updated_count} updated, {documents_skipped_count} unchanged, "
                    f"{documents_deleted_count} deleted) from {source_name_val}. "
                    f"Extracted {total_claims_extracted} atomic claims and surfaced {total_conflicts_detected} potential conflicts in {exec_ms}ms."
                )

            return SyncResult(
                run_id=run_id,
                source_id=source_id_val,
                source_name=source_name_val,
                source_type=source_type_val,
                documents_synced=documents_synced_count,
                documents_created=documents_created_count,
                documents_updated=documents_updated_count,
                documents_skipped=documents_skipped_count,
                documents_deleted=documents_deleted_count,
                assets_discovered=documents_synced_count,
                assets_fetched=documents_synced_count,
                assets_deleted=documents_deleted_count,
                claims_extracted=total_claims_extracted,
                conflicts_detected=total_conflicts_detected,
                execution_time_ms=exec_ms,
                status=result_status,
                synced_at=synced_at_ts,
                message=msg,
                checkpoint=new_checkpoint,
            )
        except Exception as err:
            await self.session.rollback()
            exec_ms = max(1, int((time.perf_counter() - start_time) * 1000))
            error_code, error_msg = _sanitize_error_classification(err)
            logger.warning("Sync failed for source %s (code=%s, type=%s)", source_id_val, error_code, type(err).__name__)

            try:
                fresh_source = await self.source_repo.get_by_id(source_id_val)
                if fresh_source:
                    cfg = dict(fresh_source.connection_config or {})
                    cfg["connection_status"] = "failed"
                    cfg["last_error"] = error_msg
                    cfg["last_error_code"] = error_code
                    fresh_source.connection_config = cfg
                await self._update_run(
                    run_id,
                    stage="FAILED",
                    status_val="FAILED",
                    heartbeat=False,
                    execution_time_ms=exec_ms,
                    error_code=error_code,
                    error_summary=error_msg,
                    completed_at=_utcnow(),
                )
                await self._record_event(
                    run_id, source_org_val, source_id_val, "SYNC_FAILED",
                    error_msg,
                    level="ERROR",
                    details={"error_code": error_code},
                )
                await self.session.commit()
            except Exception:
                await self.session.rollback()

            return SyncResult(
                run_id=run_id,
                source_id=source_id_val,
                source_name=source_name_val,
                source_type=source_type_val,
                documents_synced=0,
                documents_created=0,
                documents_updated=0,
                documents_skipped=0,
                claims_extracted=0,
                conflicts_detected=0,
                execution_time_ms=exec_ms,
                status="error",
                error_code=error_code,
                synced_at=_utcnow(),
                message=f"Sync failed for {source_name_val}: {error_msg}",
            )

    async def sync_all_organization_sources(
        self,
        organization_id: uuid.UUID,
        use_mock_llm: bool | None = None,
        user_id: uuid.UUID | None = None,
    ) -> list[SyncResult]:
        """Paginate ALL active data sources for an org and route every sync through the durable queue."""
        from app.ingestion.scheduler import DurableConnectorJobQueue

        q = DurableConnectorJobQueue()
        results: list[SyncResult] = []
        offset = 0
        page_size = 100
        while True:
            batch = (
                await self.session.scalars(
                    select(DataSource)
                    .where(
                        DataSource.organization_id == organization_id,
                        DataSource.status == RecordStatus.ACTIVE,
                    )
                    .order_by(DataSource.created_at.asc(), DataSource.id.asc())
                    .offset(offset)
                    .limit(page_size)
                )
            ).all()
            if not batch:
                break
            offset += len(batch)
            source_snaps = [
                (
                    s.id,
                    s.name,
                    s.source_type,
                    s.organization_id,
                    s.workspace_id,
                    s.owner_id,
                    s.status,
                    int(getattr(s, "config_revision", 1) or 1),
                    dict(s.connection_config or {}),
                    dict(s.scope_config or {}),
                )
                for s in batch
                if str((s.connection_config or {}).get("connection_status") or "").lower() != "disconnected"
            ]
            # Release session before durable queue creates run rows.
            await self.session.commit()
            from types import SimpleNamespace
            for sid, sname, stype, sorg, sws, sowner, sstat, srev, scfg, sscope in source_snaps:
                try:
                    snap = SimpleNamespace(
                        id=sid,
                        name=sname,
                        source_type=stype,
                        organization_id=sorg,
                        workspace_id=sws,
                        owner_id=sowner,
                        status=sstat,
                        config_revision=srev,
                        connection_config=scfg,
                        scope_config=sscope,
                    )
                    run, created = await q.enqueue_sync_run(
                        snap,
                        trigger_type="manual",
                        initiated_by_user_id=user_id or sowner,
                        use_mock_llm=use_mock_llm,
                    )
                    if created:
                        raw = await q.execute_run(run.id)
                        results.append(SyncResult.model_validate(raw))
                    else:
                        results.append(
                            SyncResult(
                                run_id=run.id,
                                source_id=sid,
                                source_name=sname,
                                source_type=stype,
                                documents_synced=run.documents_synced,
                                claims_extracted=run.claims_extracted,
                                conflicts_detected=run.conflicts_detected,
                                execution_time_ms=run.execution_time_ms,
                                status="running" if run.status in ("QUEUED", "RUNNING") else run.status.lower(),
                                synced_at=_utcnow(),
                                message=f"Existing run {run.id} active.",
                            )
                        )
                except Exception as e:
                    code, msg = _sanitize_error_classification(e)
                    results.append(
                        SyncResult(
                            source_id=sid,
                            source_name=sname,
                            source_type=stype,
                            documents_synced=0,
                            claims_extracted=0,
                            conflicts_detected=0,
                            execution_time_ms=0,
                            status="error",
                            error_code=code,
                            synced_at=_utcnow(),
                            message=f"Sync failed for {sname}: {msg}",
                        )
                    )
            if len(batch) < page_size:
                break
        return results

    async def discover_source_assets(self, source_id: uuid.UUID) -> list[DiscoveredAsset]:
        source = await self.source_repo.get_by_id(source_id)
        if not source:
            raise ValueError(f"Data source {source_id} not found.")
        if (source.source_type or "").lower().strip() in (
            "mongodb", "mongo", "mongo_atlas", "mongodb_atlas", "mongodb_self", "documentdb", "cosmos_mongo",
        ):
            raise RuntimeError(
                "MongoDB connectivity is temporarily contained (fail-closed) pending qualified "
                "network-layer egress controls. Existing stored credentials and synced evidence are preserved."
            )
        connector = self.get_connector_for_source(source)
        if hasattr(connector, "discover_assets"):
            return await connector.discover_assets()
        return []

    async def update_selected_assets(
        self,
        source_id: uuid.UUID,
        selected_asset_ids: list[str],
    ) -> DataSource:
        source = await self.source_repo.get_by_id(source_id)
        if not source:
            raise ValueError(f"Data source {source_id} not found.")
        cfg = dict(source.connection_config or {})
        cfg["selected_assets"] = selected_asset_ids
        source.connection_config = cfg
        await self.session.flush()
        await self.session.commit()
        return source

    async def fetch_native_assets(
        self,
        source_id: uuid.UUID,
        sync_mode: SyncMode = SyncMode.INITIAL_FULL,
    ) -> list[RawSourceAsset]:
        source = await self.source_repo.get_by_id(source_id)
        if not source:
            raise ValueError(f"Data source {source_id} not found.")
        if (source.source_type or "").lower().strip() in (
            "mongodb", "mongo", "mongo_atlas", "mongodb_atlas", "mongodb_self", "documentdb", "cosmos_mongo",
        ):
            raise RuntimeError(
                "MongoDB connectivity is temporarily contained (fail-closed) pending qualified "
                "network-layer egress controls. Existing stored credentials and synced evidence are preserved."
            )
        connector = self.get_connector_for_source(source)
        cfg = source.connection_config or {}
        if hasattr(connector, "fetch_native_assets"):
            return await connector.fetch_native_assets(
                selected_asset_ids=cfg.get("selected_assets"),
                sync_mode=sync_mode,
                checkpoint=cfg.get("sync_checkpoint"),
            )
        return []

    async def fetch_canonical_envelopes(
        self,
        source_id: uuid.UUID,
        sync_mode: SyncMode = SyncMode.INITIAL_FULL,
    ) -> list[Any]:
        source = await self.source_repo.get_by_id(source_id)
        if not source:
            raise ValueError(f"Data source {source_id} not found.")
        from app.ingestion.envelope import EnvelopeFactory

        raw_assets = await self.fetch_native_assets(source_id, sync_mode=sync_mode)
        return [
            EnvelopeFactory.create_from_raw_asset(
                raw_asset=ra,
                organization_id=source.organization_id,
                source_id=source.id,
                source_intent=source.source_intent,
                access_scope={"source_name": source.name, "organization_id": str(source.organization_id)},
                extra_metadata={"source_type": source.source_type},
            )
            for ra in raw_assets
        ]
