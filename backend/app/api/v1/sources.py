import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# PQ4-D06: MongoDB driver TLS/SRV/replica discovery cannot be IP-pinned in-process.
# Fail closed on all reachable runtime paths until qualified network-layer egress controls exist.
MONGODB_SOURCE_TYPES = frozenset({
    "mongodb", "mongo", "mongo_atlas", "mongodb_atlas", "mongodb_self", "documentdb", "cosmos_mongo",
})
MONGODB_EGRESS_CONTAINMENT_MESSAGE = (
    "MongoDB connectivity is temporarily contained (fail-closed) pending qualified network-layer egress controls. "
    "The MongoDB driver can re-resolve DNS and follow advertised replica-set members outside in-process IP pinning. "
    "Existing stored credentials and synced evidence are preserved."
)


def _is_mongodb_source_type(source_type: str | None) -> bool:
    return (source_type or "").lower().strip() in MONGODB_SOURCE_TYPES

from sqlalchemy import select
from app.api.resource_access import workspace_access, workspace_sources
from app.core.encryption import (
    CredentialDecryptionError,
    CredentialEncryptionError,
    EncryptionService,
    MASKED_SECRET_VALUE,
    is_masked_secret,
)
from app.core.outbound_security import (
    OutboundNetworkError,
    credential_bindings_match,
    derive_credential_binding,
    validate_db_target,
    validate_outbound_url,
)
from app.core.permissions import Permission
from app.api.resource_access import active_member, folder_scope, require_isolated_document, workspace_claim_ids
from app.core.permissions import normalize_role_str
from app.services.folder_service import FolderService
from app.db.repositories.claim_repository import conflict_scope
from app.db.database import get_db
from app.db.enums import SourceFamily, SourceIntent
from app.db.models.connector_sync_run import ConnectorAsset, ConnectorSyncEvent, ConnectorSyncRun
from app.db.models.data_source import DataSource
from app.db.models.user import User
from app.db.repositories.data_source_repository import DataSourceRepository
from app.ingestion.base import DiscoveredAsset, RawSourceAsset
from app.ingestion.connector_registry import (
    ConnectorRegistry,
    get_default_capabilities,
    get_default_intent,
    resolve_source_family,
)
from app.ingestion.connectors.confluence_connector import ConfluenceConnector
from app.ingestion.connectors.github_connector import GitHubConnector, sanitize_github_repo
from app.ingestion.connectors.jira_connector import JiraConnector
from app.ingestion.connectors.kafka_connector import KafkaConnector
from app.ingestion.connectors.mongodb_connector import MongoDbConnector
from app.ingestion.connectors.postgres_connector import PostgresConnector
from app.ingestion.connectors.salesforce_connector import SalesforceConnector
from app.ingestion.connectors.slack_connector import SlackConnector
from app.ingestion.connectors.universal_driver import UniversalConnectorDriver
from app.ingestion.scheduler import job_queue
from app.ingestion.sync_engine import SyncEngine, SyncResult, resolve_connector_llm_policy
from app.schemas.data_source import (
    ConnectionTestRequest,
    ConnectionTestResult,
    DataSourceCreate,
    DataSourceResponse,
    DataSourceUpdate,
    ResourceDiscoveryRequest,
    ResourceDiscoveryResponse,
    ScheduleUpdateRequest,
)
from app.schemas.source_scope import SourceInventoryItem, SourceInventoryResponse
from app.services.activity_service import ActivityService
from app.services.claim_gate_evaluator import ClaimGateEvaluator

router = APIRouter(prefix="/sources", tags=["sources"])

LIVE_SUPPORTED_PROVIDERS = {
    "github",
    "mongodb",
    "mongodb_atlas",
    "jira",
    "confluence",
    "postgresql",
    "postgres",
    "slack",
}


def _mask_source_response(source: DataSource) -> DataSourceResponse:
    """Creates a safe DataSourceResponse with all credentials and secrets redacted."""
    cfg = source.connection_config or {}
    safe_config = EncryptionService.redact_credentials(cfg)
    enc = cfg.get("_encrypted_credentials")
    if enc:
        safe_config["credentials_configured"] = True
        safe_config["credential_key_id"] = EncryptionService.extract_key_id(enc)
    else:
        safe_config["credentials_configured"] = False
    res = DataSourceResponse.model_validate(source)
    res.connection_config = safe_config
    return res


def _clean_secret(value: Any) -> str:
    """Return stripped non-masked secret string, or empty string if absent/redacted placeholder."""
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    if not stripped or is_masked_secret(stripped):
        return ""
    return stripped


def _secure_and_validate_config(
    source_type: str,
    raw_config: dict[str, Any],
    test_passed: bool,
    *,
    existing_encrypted: str | None = None,
    credential_action: str = "preserve",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Validate connector configuration and safely handle credentials:
    - preserve: keep existing encrypted credentials unless new non-masked values are supplied.
    - replace: require/store new non-masked credentials under the active key.
    - clear: remove stored encrypted credentials and mark disconnected.
    Never encrypts masked placeholders ('••••••••').
    """
    stype = (source_type or "").lower().strip()
    action = (credential_action or "preserve").lower().strip()
    if action not in ("preserve", "replace", "clear"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid credential_action. Must be 'preserve', 'replace', or 'clear'.",
        )

    clean_cfg = dict(raw_config or {})
    clean_cfg.pop("_encrypted_credentials", None)
    clean_cfg.pop("credentials_configured", None)
    clean_cfg.pop("credential_key_id", None)

    schedule_val = str(clean_cfg.get("schedule", "off")).lower().strip()
    if schedule_val not in ("off", "1m", "10m"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid synchronization schedule '{schedule_val}'. Must be 'off', '1m', or '10m'."
        )

    # Start from existing secrets only when preserving and caller did not clear them.
    existing_secrets: dict[str, Any] = {}
    if existing_encrypted and action == "preserve":
        try:
            existing_secrets = EncryptionService.decrypt_payload(existing_encrypted)
        except CredentialDecryptionError:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Stored credentials could not be decrypted; use credential_action='replace' to re-enter them.",
            )

    # Provider specific validations & secret extractions
    secret_payload: dict[str, Any] = {} if action == "clear" else dict(existing_secrets)

    if stype in ("github", "repo", "git"):
        repo = clean_cfg.get("repo") or clean_cfg.get("repository") or ""
        if not repo.strip():
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="GitHub repository name is required.")
        token = _clean_secret(clean_cfg.get("token")) or _clean_secret(clean_cfg.get("access_token"))
        if action == "replace" and not token:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="A non-masked GitHub token is required when replacing credentials.")
        if token and action != "clear":
            secret_payload["token"] = token
            secret_payload["access_token"] = token

    elif stype in ("mongodb", "mongodb_atlas", "mongo"):
        # Canonicalize & encrypt ALL URI aliases; never leave plaintext URI alias in persisted JSON.
        raw_uri = str(
            clean_cfg.get("connection_string")
            or clean_cfg.get("uri")
            or clean_cfg.get("mongo_uri")
            or clean_cfg.get("mongoUri")
            or ""
        ).strip()
        for alias in ("uri", "mongo_uri", "mongoUri"):
            clean_cfg.pop(alias, None)
        database = clean_cfg.get("database") or ""
        if not database.strip():
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="MongoDB database name is required.")
        if action == "clear":
            clean_cfg["connection_string"] = ""
        elif raw_uri and MASKED_SECRET_VALUE not in raw_uri:
            clean_uri = MongoDbConnector._sanitize_uri(raw_uri)
            clean_cfg["connection_string"] = clean_uri
            secret_payload["connection_string"] = clean_uri
        elif existing_secrets.get("connection_string"):
            clean_cfg["connection_string"] = existing_secrets["connection_string"]
        else:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="MongoDB connection string is required.")
        pwd = _clean_secret(clean_cfg.get("password"))
        if pwd and action != "clear":
            secret_payload["password"] = pwd

    elif stype in ("jira", "jira_issues"):
        base_url = clean_cfg.get("base_url") or clean_cfg.get("url") or ""
        email = clean_cfg.get("user_email") or clean_cfg.get("email") or ""
        token = _clean_secret(clean_cfg.get("api_token")) or _clean_secret(clean_cfg.get("token"))
        project = clean_cfg.get("project_key") or ""
        if not base_url.strip() or not email.strip() or not project.strip():
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Jira requires base URL, user email, and project key.")
        if action != "clear" and not (token or secret_payload.get("api_token")):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Jira requires a valid API token.")
        try:
            clean_cfg["base_url"] = validate_outbound_url(base_url, resolve_dns=False)
        except ValueError as err:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(err))
        if token and action != "clear":
            secret_payload["api_token"] = token
            secret_payload["token"] = token

    elif stype in ("confluence", "wiki"):
        base_url = clean_cfg.get("base_url") or clean_cfg.get("url") or ""
        email = clean_cfg.get("user_email") or clean_cfg.get("email") or ""
        token = _clean_secret(clean_cfg.get("api_token")) or _clean_secret(clean_cfg.get("token"))
        raw_space = clean_cfg.get("space_key") or clean_cfg.get("space_keys") or clean_cfg.get("spaces") or ""
        parsed_spaces = ConfluenceConnector._parse_space_keys(raw_space)
        if not base_url.strip() or not email.strip() or not parsed_spaces:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Confluence requires base URL, user email, and at least one target space key.")
        if action != "clear" and not (token or secret_payload.get("api_token")):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Confluence requires a valid API token.")
        clean_cfg["space_key"] = ",".join(parsed_spaces)
        clean_cfg["space_keys"] = parsed_spaces
        try:
            clean_cfg["base_url"] = ConfluenceConnector._normalize_base_url(validate_outbound_url(base_url, resolve_dns=False))
        except ValueError as err:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(err))
        if token and action != "clear":
            secret_payload["api_token"] = token
            secret_payload["token"] = token

    elif stype in ("postgresql", "postgres"):
        host = clean_cfg.get("host") or ""
        port = int(clean_cfg.get("port") or 5432)
        database = clean_cfg.get("database") or ""
        username = clean_cfg.get("username") or ""
        password = _clean_secret(clean_cfg.get("password"))
        if not host.strip() or not database.strip() or not username.strip():
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="PostgreSQL requires host, database, and username.")
        try:
            validate_db_target(host.strip(), port, resolve_dns=False)
        except OutboundNetworkError as err:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(err))
        if action == "replace" and not password:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="A non-masked password is required when replacing PostgreSQL credentials.")
        if password and action != "clear":
            secret_payload["password"] = password

    elif stype in ("slack", "slack_channel", "slack_workspace"):
        token = _clean_secret(clean_cfg.get("bot_token")) or _clean_secret(clean_cfg.get("token")) or _clean_secret(clean_cfg.get("access_token"))
        if action != "clear":
            effective_token = token or str(secret_payload.get("bot_token") or "")
            if not effective_token or not effective_token.startswith("xoxb-"):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Slack Bot User OAuth Token is required and must start with 'xoxb-'."
                )
            if token:
                secret_payload["bot_token"] = token
                secret_payload["token"] = token

        raw_ch = clean_cfg.get("channels", [])
        if isinstance(raw_ch, str):
            clean_cfg["channels"] = [c.strip().lstrip("#") for c in raw_ch.split(",") if c.strip()]
        elif isinstance(raw_ch, list):
            clean_cfg["channels"] = [str(c).strip().lstrip("#") for c in raw_ch if str(c).strip()]
        clean_cfg["lookback_days"] = max(1, min(365, int(clean_cfg.get("lookback_days", 30))))

    # Also encrypt generic/specialized secrets (universal API keys, Kafka SASL, Salesforce tokens).
    if action != "clear":
        for sec_field in ("api_key", "token", "access_token", "api_token", "bot_token", "password", "secret", "client_secret", "security_token", "sasl_password", "private_key"):
            val = _clean_secret(clean_cfg.get(sec_field))
            if val and sec_field not in secret_payload:
                secret_payload[sec_field] = val

    # State transition rule: Connected ONLY after server-side verified test and never when cleared
    connection_status = "disconnected" if action == "clear" else ("connected" if test_passed else "disconnected")

    persisted_config = dict(clean_cfg)
    if action != "clear" and secret_payload:
        try:
            persisted_config["_encrypted_credentials"] = EncryptionService.encrypt_payload(secret_payload)
        except CredentialEncryptionError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Connector credential encryption is not configured on the server.",
            )
    elif action == "clear":
        persisted_config.pop("_encrypted_credentials", None)

    for k in ("password", "token", "access_token", "api_token", "bot_token", "api_key", "secret", "client_secret", "security_token", "sasl_password", "private_key"):
        if k in persisted_config and persisted_config[k]:
            persisted_config[k] = MASKED_SECRET_VALUE
    for uri_k in ("connection_string", "uri", "mongo_uri", "mongoUri"):
        if uri_k in persisted_config and persisted_config[uri_k]:
            persisted_config[uri_k] = EncryptionService.mask_uri(str(persisted_config[uri_k]))

    persisted_config["connection_status"] = connection_status
    persisted_config["schedule"] = "off" if action == "clear" else schedule_val
    if persisted_config["schedule"] in ("1m", "10m"):
        interval_secs = 60 if persisted_config["schedule"] == "1m" else 600
        persisted_config["next_sync_at"] = (datetime.now(timezone.utc) + timedelta(seconds=interval_secs)).isoformat()
    else:
        persisted_config["next_sync_at"] = None

    return persisted_config, EncryptionService.redact_credentials(persisted_config)


def source_access(permission):
    async def authorize(
        source_id: uuid.UUID,
        scope=Depends(workspace_access(permission)),
        user=Depends(active_member),
        db: AsyncSession = Depends(get_db),
    ):
        if not await db.scalar(workspace_sources(db, scope).where(DataSource.id == source_id)):
            raise HTTPException(404, "Data source not found.")
        return user

    return authorize


@router.get("/catalog")
async def get_connector_catalog(
    response: Response,
    category: str | None = Query(None, description="Optional category filter"),
    search: str | None = Query(None, description="Optional search term matching connector name, description, or id"),
    scope=Depends(workspace_access(Permission.SOURCES_READ)),
):
    """
    Get the complete catalog of supported enterprise data source connectors,
    marking the live supported providers.
    """
    # Authenticated & permission-gated: never permit shared/public HTTP caching.
    response.headers["Cache-Control"] = "private, no-store"
    all_connectors = ConnectorRegistry.get_all()
    categories = ConnectorRegistry.get_categories()

    filtered = all_connectors
    if category and category.lower() != "all":
        filtered = [c for c in filtered if c.category == category.lower()]

    if search:
        s_lower = search.lower().strip()
        filtered = [
            c for c in filtered
            if s_lower in c.name.lower() or s_lower in c.description.lower() or s_lower in c.id.lower() or s_lower in c.category_label.lower()
        ]

    connector_dicts = []
    for c in filtered:
        c_dict = c.model_dump()
        is_mongo_contained = _is_mongodb_source_type(c.id)
        is_live = (c.id in LIVE_SUPPORTED_PROVIDERS) and not is_mongo_contained
        c_dict["live_supported"] = is_live
        c_dict["availability_status"] = "temporarily_unavailable" if is_mongo_contained else ("available" if is_live else "planned")
        c_dict["containment_notice"] = MONGODB_EGRESS_CONTAINMENT_MESSAGE if is_mongo_contained else None
        c_dict["capability_manifest"] = {
            "live_supported": is_live,
            "containment_active": is_mongo_contained,
            "containment_reason": "egress_unqualified" if is_mongo_contained else None,
            "supports_inventory": (not is_mongo_contained) and (c.id in {"github", "postgresql", "postgres", "jira", "confluence", "slack"}),
            "supports_delta_sync": is_live,
            "supports_deletion_reconciliation": is_live,
            "supports_webhooks": False,
            "credential_rotation": is_live,
        }
        connector_dicts.append(c_dict)

    return {
        "total_supported": len(connector_dicts),
        "total_matched": len(connector_dicts),
        "categories": categories,
        "connectors": connector_dicts,
    }


@router.post("/test-connection", response_model=ConnectionTestResult)
async def test_source_connection(
    data: ConnectionTestRequest,
    scope=Depends(workspace_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Perform pre-flight connectivity verification for any of the supported live data sources.
    Uses real provider APIs, database drivers, and official SDKs.
    """
    stype = (data.source_type or "").lower().strip()
    dummy_org = uuid.UUID("11111111-1111-1111-1111-111111111111")
    dummy_src = uuid.uuid4()
    logger.info("Initiating live connection test for source type '%s'", stype)

    try:
        if _is_mongodb_source_type(stype):
            return ConnectionTestResult(
                success=False,
                status="blocked",
                message=MONGODB_EGRESS_CONTAINMENT_MESSAGE,
                details={"containment": "egress_unqualified"},
            )

        if stype in ("postgresql", "postgres"):
            connector = PostgresConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                connection_config=data.connection_config,
            )
            res = await connector.test_connection()

        elif stype in ("mongodb", "mongo", "mongo_atlas", "mongodb_atlas", "mongodb_self", "documentdb", "cosmos_mongo"):
            connector = MongoDbConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                connection_config=data.connection_config,
            )
            res = await connector.test_connection()

        elif stype in ("github", "repo", "git"):
            connector = GitHubConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                repo=data.connection_config.get("repo") or data.connection_config.get("repository") or "demo-org/security-standards",
                branch=data.connection_config.get("branch"),
                token=data.connection_config.get("token") or data.connection_config.get("access_token"),
            )
            res = await connector.test_connection()

        elif stype in ("jira", "jira_issues"):
            connector = JiraConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                connection_config=data.connection_config,
            )
            res = await connector.test_connection()

        elif stype in ("confluence", "wiki"):
            connector = ConfluenceConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                connection_config=data.connection_config,
            )
            res = await connector.test_connection()

        elif stype in ("kafka", "apache_kafka", "confluent"):
            connector = KafkaConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                connection_config=data.connection_config,
            )
            res = await connector.test_connection()

        elif stype in ("salesforce", "sfdc", "salesforce_crm"):
            connector = SalesforceConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                connection_config=data.connection_config,
            )
            res = await connector.test_connection()

        elif stype in ("slack", "slack_channel", "slack_workspace"):
            connector = SlackConnector(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                connection_config=data.connection_config,
            )
            res = await connector.test_connection()

        else:
            driver = UniversalConnectorDriver(
                session=db,
                organization_id=dummy_org,
                source_id=dummy_src,
                source_type=stype,
                connection_config=data.connection_config,
            )
            res = await driver.test_connection()

        # Sanitize details to guarantee zero secret leakage
        safe_details = EncryptionService.redact_credentials(res.get("details", {}))
        success = res.get("success", False)
        msg = res.get("message", "Connection verification completed.")

        if success:
            logger.info("Connection test SUCCEEDED for source type '%s': %s", stype, msg)
        else:
            logger.warning("Connection test FAILED for source type '%s': %s", stype, msg)

        return ConnectionTestResult(
            success=success,
            status=res.get("status", "ok" if success else "error"),
            message=msg,
            details=safe_details,
            tested_at=datetime.now(timezone.utc),
        )

    except Exception as e:
        logger.error("Connection test encountered unexpected exception for '%s': %s", stype, type(e).__name__)
        return ConnectionTestResult(
            success=False,
            status="error",
            message="Connection diagnostic check failed.",
            details={"source_type": data.source_type, "error_type": type(e).__name__},
            tested_at=datetime.now(timezone.utc),
        )


@router.post("/discover", response_model=ResourceDiscoveryResponse)
async def discover_source_resources(
    data: ResourceDiscoveryRequest,
    scope=Depends(workspace_access(Permission.SOURCES_MANAGE)),
):
    """
    Discover available resources (repositories, databases, collections, projects, spaces, schemas, tables)
    using the authenticated provider API or database driver.
    """
    stype = (data.source_type or "").lower().strip()
    cfg = data.connection_config or {}

    try:
        if stype in ("github", "repo", "git"):
            token = cfg.get("token") or cfg.get("access_token")
            owner = cfg.get("owner") or cfg.get("organization") or cfg.get("repo_owner")
            items = await GitHubConnector.discover_repositories(token=token, owner=owner)
            return ResourceDiscoveryResponse(source_type="github", target_resource="repositories", items=items, total_count=len(items))

        elif _is_mongodb_source_type(stype):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=MONGODB_EGRESS_CONTAINMENT_MESSAGE,
            )

        elif stype in ("jira", "jira_issues"):
            base_url = cfg.get("base_url") or cfg.get("url") or ""
            email = cfg.get("user_email") or cfg.get("email") or ""
            token = cfg.get("api_token") or cfg.get("token") or ""
            projects = await JiraConnector.discover_projects(base_url=base_url, user_email=email, api_token=token)
            return ResourceDiscoveryResponse(source_type="jira", target_resource="projects", items=projects, total_count=len(projects))

        elif stype in ("confluence", "wiki"):
            base_url = cfg.get("base_url") or cfg.get("url") or ""
            email = cfg.get("user_email") or cfg.get("email") or ""
            token = cfg.get("api_token") or cfg.get("token") or ""
            spaces = await ConfluenceConnector.discover_spaces(base_url=base_url, user_email=email, api_token=token)
            return ResourceDiscoveryResponse(source_type="confluence", target_resource="spaces", items=spaces, total_count=len(spaces))

        elif stype in ("postgresql", "postgres"):
            host = cfg.get("host", "localhost")
            port = int(cfg.get("port", 5432))
            database = cfg.get("database", "postgres")
            username = cfg.get("username", "postgres")
            password = cfg.get("password", "")
            ssl_mode = cfg.get("ssl_mode", "prefer")

            target = (data.target_resource or "").lower()
            if target == "tables" and data.parent_resource:
                tables = await PostgresConnector.discover_tables(
                    host=host, port=port, database=database, username=username, password=password, schema=data.parent_resource, ssl_mode=ssl_mode
                )
                return ResourceDiscoveryResponse(source_type="postgresql", target_resource="tables", items=tables, total_count=len(tables))
            else:
                schemas = await PostgresConnector.discover_schemas(
                    host=host, port=port, database=database, username=username, password=password, ssl_mode=ssl_mode
                )
                return ResourceDiscoveryResponse(source_type="postgresql", target_resource="schemas", items=schemas, total_count=len(schemas))

        elif stype in ("slack", "slack_channel", "slack_workspace"):
            token = cfg.get("bot_token") or cfg.get("token") or cfg.get("access_token") or ""
            channels = await SlackConnector.discover_channels(bot_token=token)
            return ResourceDiscoveryResponse(source_type="slack", target_resource="channels", items=channels, total_count=len(channels))

        return ResourceDiscoveryResponse(source_type=stype, target_resource=data.target_resource, items=[], total_count=0)

    except HTTPException:
        raise
    except OutboundNetworkError:
        correlation_id = uuid.uuid4().hex[:12]
        logger.warning(
            "Discovery blocked by outbound security policy (source_type=%s, correlation_id=%s)",
            stype,
            correlation_id,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Discovery blocked by outbound security policy (reference ID: {correlation_id}).",
        )
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.warning(
            "Discovery failed (source_type=%s, correlation_id=%s, error_type=%s)",
            stype,
            correlation_id,
            type(e).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Discovery failed (reference ID: {correlation_id}).",
        )


@router.get("", response_model=list[DataSourceResponse])
async def list_data_sources(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    include_archived: bool = Query(False, description="Whether to include decommissioned/archived sources"),
    scope=Depends(workspace_access(Permission.SOURCES_READ)),
    db: AsyncSession = Depends(get_db),
):
    """List all configured external data source connections with credentials safely redacted."""
    sources = (await db.scalars(
        select(DataSource).where(DataSource.id.in_(workspace_sources(db, scope)))
        .order_by(DataSource.created_at.desc(), DataSource.id).offset(offset).limit(limit)
    )).all()
    external_connectors = [
        s for s in sources
        if (s.source_type or "").lower().strip() not in ("file", "upload", "local_file")
        and "file upload" not in (s.name or "").lower()
        and "direct document upload" not in (s.name or "").lower()
        and (include_archived or (s.status.value if hasattr(s.status, "value") else str(s.status)).lower() not in ("deleted", "inactive", "archived"))
    ]
    return [_mask_source_response(s) for s in external_connectors]


@router.get("/{source_id}", response_model=DataSourceResponse)
async def get_data_source(
    source_id: uuid.UUID,
    actor=Depends(source_access(Permission.SOURCES_READ)),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve details for a single data source connection with credentials safely redacted."""
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")
    return _mask_source_response(source)


@router.post("", response_model=DataSourceResponse, status_code=status.HTTP_201_CREATED)
async def create_data_source(
    data: DataSourceCreate,
    _authorized_user: Optional[User] = Depends(active_member),
    scope=Depends(workspace_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Register a new live data source connection.
    Validates configuration, enforces state transition rules, and encrypts credentials at rest.
    Supports multiple independent connections to the same provider.
    """
    repo = DataSourceRepository(db)
    activity_service = ActivityService(db)
    if "organization_id" in data.model_fields_set and data.organization_id != scope[0]:
        raise HTTPException(403, "Organization mismatch.")
    if any(v and v != _authorized_user.id for v in (data.owner_id, data.user_id)):
        raise HTTPException(403, "Owner mismatch.")
    effective_owner_id = _authorized_user.id
    user_name, user_role = _authorized_user.name, _authorized_user.role.value

    # Never trust client-attested test_passed on creation; health is verified server-side only.
    raw_create_cfg = dict(data.connection_config or {})
    raw_create_cfg.pop("test_passed", None)
    persisted_config, _ = _secure_and_validate_config(data.source_type, raw_create_cfg, test_passed=False)
    create_binding = derive_credential_binding(data.source_type, raw_create_cfg) if persisted_config.get("_encrypted_credentials") else None

    # 2. Determine external identifier (unique per independent connection)
    ext_id = data.external_id
    if not ext_id:
        stype = (data.source_type or "").lower().strip()
        if stype in ("github", "repo", "git"):
            repo_val = persisted_config.get("repository") or persisted_config.get("repo") or "repo"
            ext_id = f"github://{repo_val}/{uuid.uuid4().hex[:6]}"
        elif stype in ("mongodb", "mongodb_atlas", "mongo"):
            ext_id = f"mongodb://{persisted_config.get('database', 'db')}/{uuid.uuid4().hex[:6]}"
        elif stype in ("jira", "jira_issues"):
            ext_id = f"jira://{persisted_config.get('project_key', 'project')}/{uuid.uuid4().hex[:6]}"
        elif stype in ("confluence", "wiki"):
            ext_id = f"confluence://{persisted_config.get('space_key', 'space')}/{uuid.uuid4().hex[:6]}"
        elif stype in ("postgresql", "postgres"):
            ext_id = f"postgresql://{persisted_config.get('host', 'localhost')}:{persisted_config.get('port', 5432)}/{persisted_config.get('database', 'db')}/{uuid.uuid4().hex[:6]}"
        else:
            ext_id = f"{stype}://{uuid.uuid4().hex[:8]}"

    fam = data.source_family or resolve_source_family(data.source_type)
    intent = data.source_intent or get_default_intent(data.source_type)
    caps = data.capabilities or get_default_capabilities(data.source_type)
    scope_cfg = data.scope_config or {}

    source = await repo.get_or_create(
        workspace_id=scope[1],
        organization_id=scope[0],
        name=data.name.strip(),
        source_type=data.source_type,
        external_id=ext_id,
        authority_level=data.authority_level,
        connection_config=persisted_config,
        owner_id=effective_owner_id,
        source_family=fam,
        source_intent=intent,
        scope_config=scope_cfg,
        capabilities=caps,
    )
    if create_binding is not None:
        source.credential_binding = create_binding
    source.health_status = "unverified"
    source.health_verified_revision = None

    await activity_service.log_activity(
        organization_id=scope[0],
        user_id=effective_owner_id,
        user_name=user_name,
        user_role=user_role,
        action_type="SOURCE_CREATED",
        target_type="data_source",
        target_id=str(source.id),
        target_title=source.name,
        domain="Engineering & Platform",
        details={
            "source_type": source.source_type,
            "source_family": source.source_family.value,
            "source_intent": source.source_intent.value,
            "authority_level": source.authority_level,
            "status": persisted_config.get("connection_status", "disconnected"),
            "schedule": persisted_config.get("schedule", "off"),
        },
    )
    await db.commit()
    return _mask_source_response(source)


@router.put("/{source_id}", response_model=DataSourceResponse)
async def update_data_source(
    source_id: uuid.UUID,
    data: DataSourceUpdate,
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Updates configuration, authority level, or display name for an existing connection."""
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    if data.name:
        source.name = data.name.strip()
    if data.source_family:
        source.source_family = data.source_family
    if data.source_intent:
        source.source_intent = data.source_intent
    if data.scope_config is not None:
        source.scope_config = data.scope_config
    if data.capabilities is not None:
        source.capabilities = data.capabilities
    if data.authority_level is not None:
        source.authority_level = data.authority_level

    cred_action = (data.credential_action or "preserve").lower().strip()
    if data.connection_config is not None or cred_action in ("clear", "replace"):
        current_cfg = dict(source.connection_config or {})
        existing_enc = current_cfg.get("_encrypted_credentials")
        merged = {**current_cfg, **(data.connection_config or {})}
        new_binding = derive_credential_binding(source.source_type, merged)

        # LC-01: Refuse to silently reuse stored credentials when the destination/origin/account changed!
        if existing_enc and cred_action == "preserve":
            prior_binding = source.credential_binding or derive_credential_binding(source.source_type, current_cfg)
            if not credential_bindings_match(prior_binding, new_binding):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Destination or account changed. Provide fresh credentials with credential_action='replace' or clear existing credentials first.",
                )

        # Server-side health resets to unverified on destination or credential change.
        persisted_config, _ = _secure_and_validate_config(
            source.source_type,
            merged,
            test_passed=False if (cred_action in ("clear", "replace") or data.connection_config) else (current_cfg.get("connection_status") == "connected"),
            existing_encrypted=existing_enc,
            credential_action=cred_action,
        )
        source.connection_config = persisted_config
        source.config_revision = int(getattr(source, "config_revision", 1) or 1) + 1
        if cred_action == "clear":
            source.credential_binding = None
            source.health_status = "unverified"
            source.health_verified_revision = None
        elif persisted_config.get("_encrypted_credentials"):
            source.credential_binding = new_binding
            source.health_status = "unverified"
            source.health_verified_revision = None

    source.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await db.commit()
    return _mask_source_response(source)


@router.post("/{source_id}/rotate-credentials")
async def rotate_source_credentials(
    source_id: uuid.UUID,
    _authorized_user: User = Depends(source_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Re-encrypt stored connector credentials under the current active keyring key without exposing plaintext."""
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")
    cfg = dict(source.connection_config or {})
    enc = cfg.get("_encrypted_credentials")
    if not enc:
        return {
            "source_id": str(source.id),
            "rotated": False,
            "credentials_configured": False,
            "key_id": EncryptionService.get_active_key_id(),
        }
    try:
        new_token, active_kid, changed = EncryptionService.rotate_payload(enc)
    except CredentialDecryptionError:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Stored credentials could not be decrypted for rotation.")
    if changed:
        cfg["_encrypted_credentials"] = new_token
        source.connection_config = cfg
        source.config_revision = int(getattr(source, "config_revision", 1) or 1) + 1
        source.updated_at = datetime.now(timezone.utc)
        await db.commit()
    return {
        "source_id": str(source.id),
        "rotated": changed,
        "credentials_configured": True,
        "key_id": active_kid,
    }


@router.get("/{source_id}/inventory", response_model=SourceInventoryResponse)
async def get_source_inventory(
    source_id: uuid.UUID,
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_READ)),
    db: AsyncSession = Depends(get_db),
):
    """
    Discovers available selectable entities (tables, collections, repos, files, spaces)
    within the configured data source without converting them to markdown or extracting claims prematurely.
    """
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    stype = (source.source_type or "").lower().strip()
    cfg = dict(source.connection_config or {})
    if "_encrypted_credentials" in cfg:
        decrypted = EncryptionService.decrypt_payload(cfg["_encrypted_credentials"])
        cfg.update(decrypted)

    items = []
    try:
        if _is_mongodb_source_type(stype):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=MONGODB_EGRESS_CONTAINMENT_MESSAGE,
            )

        if stype in ("postgresql", "postgres"):
            connector = PostgresConnector(
                session=db,
                organization_id=source.organization_id,
                source_id=source.id,
                connection_config=cfg,
                scope_config=source.scope_config,
                source_intent=source.source_intent,
            )
            res = await connector.discover_inventory()
            items = res.get("items", [])
        elif stype in ("mongodb", "mongodb_atlas", "mongo"):
            connector = MongoDbConnector(
                session=db,
                organization_id=source.organization_id,
                source_id=source.id,
                connection_config=cfg,
                scope_config=source.scope_config,
                source_intent=source.source_intent,
            )
            res = await connector.discover_inventory()
            items = res.get("items", [])
        elif stype in ("github", "repo", "git"):
            connector = GitHubConnector(
                session=db,
                organization_id=source.organization_id,
                source_id=source.id,
                repo=cfg.get("repo") or cfg.get("repository") or "demo-org/security-standards",
                branch=cfg.get("branch"),
                token=cfg.get("token") or cfg.get("access_token"),
                scope_config=source.scope_config,
                source_intent=source.source_intent,
            )
            res = await connector.discover_inventory()
            items = res.get("items", [])
        elif stype in ("confluence", "wiki"):
            raw_spaces = cfg.get("space_keys") or [cfg.get("space_key", "default")]
            items = [
                {
                    "id": sp,
                    "name": f"Space: {sp}",
                    "item_type": "space",
                    "parent": None,
                    "is_selectable": True,
                    "metadata": {},
                }
                for sp in raw_spaces if sp
            ]
        elif stype in ("jira", "jira_issues"):
            pkey = cfg.get("project_key", "default")
            items = [
                {
                    "id": pkey,
                    "name": f"Project: {pkey}",
                    "item_type": "project",
                    "parent": None,
                    "is_selectable": True,
                    "metadata": {},
                }
            ]
        elif stype in ("slack", "slack_channel", "slack_workspace"):
            token = cfg.get("bot_token") or cfg.get("token") or cfg.get("access_token") or ""
            channels = await SlackConnector.discover_channels(bot_token=token) if token else []
            items = [
                {
                    "id": str(ch.get("id") or ch.get("name")),
                    "name": f"#{ch.get('name', ch.get('id', 'channel'))}",
                    "item_type": "channel",
                    "parent": None,
                    "is_selectable": True,
                    "metadata": {
                        "is_private": bool(ch.get("is_private", False)),
                        "num_members": ch.get("num_members"),
                    },
                }
                for ch in channels
            ]
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.warning(
            "Inventory discovery failed for source %s (correlation_id=%s, error_type=%s)",
            str(source_id),
            correlation_id,
            type(e).__name__,
        )

    inventory_items = [
        SourceInventoryItem(
            id=it["id"],
            name=it.get("name", it["id"]),
            item_type=it.get("item_type", "entity"),
            parent=it.get("parent"),
            is_selectable=it.get("is_selectable", True),
            metadata=it.get("metadata", {}),
        )
        for it in items
    ]

    return SourceInventoryResponse(
        source_id=source.id,
        source_type=source.source_type,
        source_family=source.source_family,
        items=inventory_items,
        total_count=len(inventory_items),
        discovered_at=datetime.now(timezone.utc).isoformat(),
    )


@router.post("/{source_id}/scope", response_model=DataSourceResponse)
async def update_source_scope(
    source_id: uuid.UUID,
    scope_config: dict[str, Any],
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Sets the granular extraction scope (selected tables, collections, branches, channels, or paths)
    for a data source.
    """
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    source.scope_config = scope_config
    # Also mirror into connection_config for Layer 2 compatibility
    cfg = dict(source.connection_config or {})
    if "selected_entities" in scope_config:
        cfg["selected_assets"] = scope_config["selected_entities"]
    elif "selected_assets" in scope_config:
        cfg["selected_assets"] = scope_config["selected_assets"]
    source.connection_config = cfg

    source.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await db.commit()
    return _mask_source_response(source)


@router.get("/{source_id}/discover-assets")
async def discover_source_assets(
    source_id: uuid.UUID,
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_READ)),
    db: AsyncSession = Depends(get_db),
):
    """Layer 2 endpoint: Discovers assets within a data source."""
    inv = await get_source_inventory(source_id=source_id, _authorized_user=_authorized_user, db=db)
    return {
        "source_id": str(source_id),
        "source_type": inv.source_type,
        "source_family": inv.source_family.value,
        "assets": [
            {
                "id": it.id,
                "name": it.name,
                "asset_type": it.asset_type or it.item_type,
                "parent_scope": it.parent_scope or it.parent,
                "is_selectable": it.is_selectable,
                "metadata": it.metadata,
            }
            for it in inv.items
        ],
        "total_count": inv.total_count,
        "discovered_at": inv.discovered_at,
    }


@router.post("/{source_id}/select-assets", response_model=DataSourceResponse)
async def select_source_assets(
    source_id: uuid.UUID,
    data: dict[str, Any],
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Layer 2 endpoint: Selects specific assets/entities for sync."""
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    selected_ids = data.get("selected_asset_ids") or data.get("selected_assets") or []
    current_scope = dict(source.scope_config or {})
    current_scope["selected_assets"] = selected_ids
    current_scope["selected_entities"] = selected_ids
    source.scope_config = current_scope

    current_cfg = dict(source.connection_config or {})
    current_cfg["selected_assets"] = selected_ids
    source.connection_config = current_cfg

    source.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await db.commit()
    return _mask_source_response(source)


@router.post("/{source_id}/schedule", response_model=DataSourceResponse)
async def update_source_schedule(
    source_id: uuid.UUID,
    data: ScheduleUpdateRequest,
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Updates the synchronization schedule ('off', '1m', '10m') for a connection."""
    sch = data.schedule.lower().strip()
    if sch not in ("off", "1m", "10m"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Schedule must be 'off', '1m', or '10m'.")

    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    cfg = dict(source.connection_config or {})
    cfg["schedule"] = sch
    if sch in ("1m", "10m"):
        interval_secs = 60 if sch == "1m" else 600
        cfg["next_sync_at"] = (datetime.now(timezone.utc) + timedelta(seconds=interval_secs)).isoformat()
    else:
        cfg["next_sync_at"] = None

    source.connection_config = cfg
    source.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await db.commit()
    return _mask_source_response(source)


@router.post("/{source_id}/disconnect", response_model=DataSourceResponse)
async def disconnect_source(
    source_id: uuid.UUID,
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Disconnects a connector, setting its status to 'disconnected' and disabling automatic schedules."""
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    cfg = dict(source.connection_config or {})
    cfg["connection_status"] = "disconnected"
    cfg["schedule"] = "off"
    cfg["next_sync_at"] = None

    source.connection_config = cfg
    source.config_revision = int(getattr(source, "config_revision", 1) or 1) + 1
    source.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await db.commit()
    return _mask_source_response(source)


@router.post("/{source_id}/sync", response_model=SyncResult)
async def sync_single_source(
    source_id: uuid.UUID,
    use_mock_llm: Optional[bool] = Query(None, description="Dev/test only; server policy governs production extraction"),
    async_mode: bool = Query(False, description="When true, enqueue a durable run and return immediately with run_id"),
    idempotency_key: Optional[str] = Query(None, max_length=128),
    _authorized_user: Optional[User] = Depends(source_access(Permission.SOURCES_SYNC)),
    db: AsyncSession = Depends(get_db),
):
    """Trigger a durable synchronization run for a specific connector."""
    sync_engine = SyncEngine(db)
    activity_service = ActivityService(db)
    repo = DataSourceRepository(db)
    source = await repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    if _is_mongodb_source_type(source.source_type):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=MONGODB_EGRESS_CONTAINMENT_MESSAGE,
        )

    try:
        provider_name, effective_use_mock = resolve_connector_llm_policy(use_mock_llm)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))

    user_id = _authorized_user.id
    user_name, user_role = _authorized_user.name, _authorized_user.role.value
    source_org_id = source.organization_id
    source_name = source.name
    source_type = source.source_type
    source_id_str = str(source.id)

    try:
        from types import SimpleNamespace
        source_snapshot = SimpleNamespace(
            id=source.id,
            organization_id=source.organization_id,
            workspace_id=source.workspace_id,
            owner_id=source.owner_id,
            name=source.name,
            status=source.status,
            config_revision=int(getattr(source, "config_revision", 1) or 1),
            scope_config=dict(source.scope_config or {}),
            connection_config=dict(source.connection_config or {}),
        )
        # Release caller session transaction lock before separate durable-queue session inserts FK row.
        await db.commit()
        try:
            run, created = await job_queue.enqueue_sync_run(
                source_snapshot,
                trigger_type="manual",
                initiated_by_user_id=user_id,
                idempotency_key=idempotency_key,
                use_mock_llm=effective_use_mock,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
        if not created:
            return SyncResult(
                run_id=run.id,
                source_id=source_id,
                source_name=source_name,
                source_type=source_type,
                documents_synced=run.documents_synced,
                documents_created=run.documents_created,
                documents_updated=run.documents_updated,
                documents_skipped=run.documents_skipped,
                documents_deleted=run.documents_deleted,
                claims_extracted=run.claims_extracted,
                conflicts_detected=run.conflicts_detected,
                execution_time_ms=run.execution_time_ms,
                status="running" if run.status in ("QUEUED", "RUNNING") else run.status.lower(),
                synced_at=run.updated_at or datetime.now(timezone.utc),
                message=f"Existing durable sync run {run.id} returned (status={run.status}).",
            )
        if async_mode:
            return SyncResult(
                run_id=run.id,
                source_id=source.id,
                source_name=source_name,
                source_type=source_type,
                documents_synced=0,
                claims_extracted=0,
                conflicts_detected=0,
                execution_time_ms=0,
                status="queued",
                synced_at=datetime.now(timezone.utc),
                message=f"Durable sync run {run.id} queued (provider={provider_name}).",
            )

        # LC-12: Route inline sync through the EXACT same claimed, fenced, heartbeated queue execution!
        raw_res = await job_queue.execute_run(run.id)
        if isinstance(raw_res, dict) and "source_id" not in raw_res:
            # Run was already completed concurrently by a background worker.
            return SyncResult(
                run_id=run.id,
                source_id=source_id,
                source_name=source_name,
                source_type=source_type,
                documents_synced=int(run.documents_synced or 0),
                documents_created=int(run.documents_created or 0),
                documents_updated=int(run.documents_updated or 0),
                documents_skipped=int(run.documents_skipped or 0),
                documents_deleted=int(run.documents_deleted or 0),
                claims_extracted=int(run.claims_extracted or 0),
                conflicts_detected=int(run.conflicts_detected or 0),
                execution_time_ms=int(run.execution_time_ms or 0),
                status=str(raw_res.get("status") or "error").lower(),
                synced_at=run.updated_at or datetime.now(timezone.utc),
                message=f"Durable sync run {run.id} finished (status={raw_res.get('status')}).",
            )
        result = SyncResult.model_validate(raw_res)
        if result.status == "success":
            await activity_service.log_activity(
                organization_id=source_org_id,
                user_id=user_id,
                user_name=user_name,
                user_role=user_role,
                action_type="SOURCE_SYNCED",
                target_type="data_source",
                target_id=source_id_str,
                target_title=source_name,
                domain="Engineering & Platform",
                details={
                    "run_id": str(run.id),
                    "documents_synced": result.documents_synced,
                    "documents_created": result.documents_created,
                    "documents_skipped": result.documents_skipped,
                    "documents_deleted": result.documents_deleted,
                    "claims_extracted": result.claims_extracted,
                    "execution_time_ms": result.execution_time_ms,
                },
            )
            await db.commit()
        return result
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as exc:
        ref = uuid.uuid4().hex[:8]
        logger.error("Connector sync failed (source_id=%s, ref=%s, error_type=%s)", source_id, ref, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Connector sync failed (reference ID: {ref}).",
        )


@router.post("/sync-all", response_model=list[SyncResult])
async def sync_all_sources(
    use_mock_llm: Optional[bool] = Query(None, description="Dev/test only; server policy governs production extraction"),
    actor: User = Depends(active_member),
    scope=Depends(workspace_access(Permission.SOURCES_SYNC)),
    db: AsyncSession = Depends(get_db),
):
    """Trigger synchronization across all registered connectors for an organization."""
    organization_id = scope[0]
    try:
        _, effective_use_mock = resolve_connector_llm_policy(use_mock_llm)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if await db.scalar(select(DataSource.id).where(
        DataSource.organization_id == organization_id,
        ~DataSource.id.in_(workspace_sources(db, scope)),
    )):
        raise HTTPException(403, "Bulk sync requires access to every source.")
    sync_engine = SyncEngine(db)
    try:
        results = await sync_engine.sync_all_organization_sources(
            organization_id=organization_id,
            use_mock_llm=effective_use_mock,
            user_id=actor.id,
        )
        return results
    except Exception:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Bulk sync failed.")


def _serialize_run(run: ConnectorSyncRun) -> dict[str, Any]:
    return {
        "id": str(run.id),
        "source_id": str(run.source_id),
        "organization_id": str(run.organization_id),
        "workspace_id": run.workspace_id,
        "initiated_by_user_id": str(run.initiated_by_user_id) if run.initiated_by_user_id else None,
        "retry_of_run_id": str(run.retry_of_run_id) if run.retry_of_run_id else None,
        "trigger_type": run.trigger_type,
        "status": run.status,
        "stage": run.stage,
        "attempt": run.attempt,
        "max_retries": run.max_retries,
        "extraction_provider": run.extraction_provider,
        "use_mock_llm": run.use_mock_llm,
        "cancel_requested": run.cancel_requested,
        "documents_discovered": run.documents_discovered,
        "documents_synced": run.documents_synced,
        "documents_created": run.documents_created,
        "documents_updated": run.documents_updated,
        "documents_skipped": run.documents_skipped,
        "documents_deleted": run.documents_deleted,
        "claims_extracted": run.claims_extracted,
        "conflicts_detected": run.conflicts_detected,
        "execution_time_ms": run.execution_time_ms,
        "error_code": run.error_code,
        "error_summary": run.error_summary,
        "lease_expires_at": run.lease_expires_at.isoformat() if run.lease_expires_at else None,
        "heartbeat_at": run.heartbeat_at.isoformat() if run.heartbeat_at else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


@router.get("/{source_id}/runs")
async def list_source_sync_runs(
    source_id: uuid.UUID,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _actor: User = Depends(source_access(Permission.SOURCES_READ)),
    db: AsyncSession = Depends(get_db),
):
    runs = (
        await db.scalars(
            select(ConnectorSyncRun)
            .where(ConnectorSyncRun.source_id == source_id)
            .order_by(ConnectorSyncRun.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return {"source_id": str(source_id), "runs": [_serialize_run(r) for r in runs], "count": len(runs)}


@router.get("/{source_id}/runs/{run_id}")
async def get_source_sync_run(
    source_id: uuid.UUID,
    run_id: uuid.UUID,
    _actor: User = Depends(source_access(Permission.SOURCES_READ)),
    db: AsyncSession = Depends(get_db),
):
    run = await db.get(ConnectorSyncRun, run_id)
    if run is None or run.source_id != source_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sync run not found.")
    events = (
        await db.scalars(
            select(ConnectorSyncEvent)
            .where(ConnectorSyncEvent.run_id == run_id)
            .order_by(ConnectorSyncEvent.created_at.asc())
        )
    ).all()
    return {
        **_serialize_run(run),
        "events": [
            {
                "id": str(ev.id),
                "level": ev.level,
                "event_type": ev.event_type,
                "message": ev.message,
                "details": EncryptionService.redact_credentials(ev.details),
                "created_at": ev.created_at.isoformat() if ev.created_at else None,
            }
            for ev in events
        ],
    }


@router.post("/{source_id}/runs/{run_id}/cancel")
async def cancel_source_sync_run(
    source_id: uuid.UUID,
    run_id: uuid.UUID,
    _actor: User = Depends(source_access(Permission.SOURCES_SYNC)),
    db: AsyncSession = Depends(get_db),
):
    run = await db.get(ConnectorSyncRun, run_id)
    if run is None or run.source_id != source_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sync run not found.")
    await db.commit()
    updated = await job_queue.cancel_run(run_id)
    return _serialize_run(updated) if updated is not None else {"id": str(run_id), "status": "NOT_FOUND"}


@router.post("/{source_id}/runs/{run_id}/retry")
async def retry_source_sync_run(
    source_id: uuid.UUID,
    run_id: uuid.UUID,
    actor: User = Depends(source_access(Permission.SOURCES_SYNC)),
    db: AsyncSession = Depends(get_db),
):
    old_run = await db.get(ConnectorSyncRun, run_id)
    if old_run is None or old_run.source_id != source_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sync run not found.")
    if old_run.status not in ("FAILED", "CANCELLED", "PARTIAL"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot retry sync run in status '{old_run.status}'. Only FAILED, CANCELLED, or PARTIAL runs are retryable.",
        )
    source = await db.get(DataSource, source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Data source not found.")
    old_run_id = old_run.id
    from types import SimpleNamespace
    source_snapshot = SimpleNamespace(
        id=source.id,
        organization_id=source.organization_id,
        workspace_id=source.workspace_id,
        owner_id=source.owner_id,
        name=source.name,
        status=source.status,
        config_revision=int(getattr(source, "config_revision", 1) or 1),
        scope_config=dict(source.scope_config or {}),
        connection_config=dict(source.connection_config or {}),
    )
    await db.commit()
    try:
        new_run, created = await job_queue.enqueue_sync_run(
            source_snapshot,
            trigger_type="retry",
            initiated_by_user_id=actor.id,
            retry_of_run_id=old_run_id,
            use_mock_llm=None,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    return {"created": created, "run": _serialize_run(new_run)}


@router.get("/{source_id}/assets")
async def list_source_assets(
    source_id: uuid.UUID,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _actor: User = Depends(source_access(Permission.SOURCES_READ)),
    db: AsyncSession = Depends(get_db),
):
    assets = (
        await db.scalars(
            select(ConnectorAsset)
            .where(ConnectorAsset.source_id == source_id)
            .order_by(ConnectorAsset.updated_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return {
        "source_id": str(source_id),
        "count": len(assets),
        "assets": [
            {
                "id": str(a.id),
                "external_asset_id": a.external_asset_id,
                "document_id": str(a.document_id) if a.document_id else None,
                "asset_type": a.asset_type,
                "source_version": a.source_version,
                "content_hash": a.content_hash,
                "status": a.status,
                "last_synced_at": a.last_synced_at.isoformat() if a.last_synced_at else None,
            }
            for a in assets
        ],
    }


@router.get("/{source_id}/artifacts")
async def get_source_artifacts(
    source_id: uuid.UUID,
    visible_ids=Depends(workspace_claim_ids),
    scope=Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns full deep-dive artifacts for a specific data source connector:
    - connector metadata
    - all synced documents
    - all extracted atomic claims
    - all conflicts originating from this connector
    """
    from sqlalchemy import or_, select
    from sqlalchemy.orm import defer, selectinload
    from app.db.models.claim import Claim
    from app.db.models.claim_conflict import ClaimConflict
    from app.db.models.document import Document

    src = await db.get(DataSource, source_id)
    if not src or src.organization_id != scope[0]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Data source connector not found")

    doc_stmt = (
        select(Document)
        .where(Document.source_id == source_id, Document.organization_id == scope[0],
               Document.folder_id.in_(FolderService(db, scope[1]).folder_ids(scope[0])))
        .options(selectinload(Document.versions))
    )
    res_docs = await db.execute(doc_stmt)
    docs = res_docs.scalars().all()
    if not docs:
        raise HTTPException(404, "Source not found.")

    version_ids = []
    docs_output = []
    for d in docs:
        for v in (d.versions or []):
            version_ids.append(v.id)
        docs_output.append({
            "id": str(d.id),
            "title": d.title,
            "document_type": d.document_type,
            "external_id": d.external_id,
            "status": d.status.value if hasattr(d.status, "value") else str(d.status),
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "versions_count": len(d.versions) if d.versions else 1
        })

    claims_output = []
    conflicts_list = []

    if version_ids:
        claims_stmt = (
            select(Claim).where(Claim.id.in_(visible_ids))
            .where(Claim.document_version_id.in_(version_ids))
            .options(
                defer(Claim.embedding),
                selectinload(Claim.evidence),
                selectinload(Claim.validity_records),
                selectinload(Claim.trust_scores),
            )
        )
        res_claims = await db.execute(claims_stmt)
        claims = res_claims.scalars().all()
        claim_ids = [c.id for c in claims]

        if claim_ids:
            conflicts_stmt = (
                select(ClaimConflict).where(conflict_scope(visible_ids))
                .where(
                    or_(
                        ClaimConflict.claim_a_id.in_(claim_ids),
                        ClaimConflict.claim_b_id.in_(claim_ids)
                    )
                )
                .options(
                    selectinload(ClaimConflict.claim_a).defer(Claim.embedding).selectinload(Claim.trust_scores),
                    selectinload(ClaimConflict.claim_b).defer(Claim.embedding).selectinload(Claim.trust_scores),
                )
            )
            res_conflicts = await db.execute(conflicts_stmt)
            raw_conflicts = res_conflicts.scalars().all()
            for cf in raw_conflicts:
                conflicts_list.append({
                    "id": str(cf.id),
                    "claim_a_id": str(cf.claim_a_id),
                    "claim_b_id": str(cf.claim_b_id),
                    "claim_a_text": cf.claim_a.claim_text if cf.claim_a else "Unknown",
                    "claim_b_text": cf.claim_b.claim_text if cf.claim_b else "Unknown",
                    "conflict_type": cf.conflict_type.value if hasattr(cf.conflict_type, "value") else str(cf.conflict_type),
                    "resolution_status": cf.resolution_status.value if hasattr(cf.resolution_status, "value") else str(cf.resolution_status),
                    "severity": getattr(cf, "severity", "HIGH"),
                    "created_at": cf.created_at.isoformat() if cf.created_at else None
                })

        for c in claims:
            score = c.trust_scores[0].overall_score if c.trust_scores else 0.95
            validity = c.validity_records[0].validity_status if c.validity_records else "valid"
            
            # Phase 1a: Read-Path Stabilization
            status_val = c.status.value if hasattr(c.status, "value") else str(c.status).lower()
            metadata = getattr(c, "claim_metadata", {}) or {}
            persisted_tier = metadata.get("certification_tier")
            if not persisted_tier:
                if status_val in ("verified", "active"):
                    persisted_tier = "AUTOMATED_CERTIFIED"
                elif status_val in ("rejected", "quarantined"):
                    persisted_tier = "QUARANTINED"
                else:
                    persisted_tier = "REVIEW_REQUIRED"

            is_canon = (persisted_tier == "AUTOMATED_CERTIFIED") and (status_val in ("verified", "active"))

            gate_res = ClaimGateEvaluator.evaluate(
                claim_id=str(c.id),
                subject=c.subject,
                predicate=c.predicate,
                object_val=c.object,
                claim_text=c.claim_text,
                claim_type=getattr(c, "claim_type", "policy"),
                status=status_val,
                metadata=metadata,
                confidence=float(score),
            )

            revalidation_audit = {
                "live_tier": gate_res.certification_tier,
                "divergence_flag": (gate_res.certification_tier != persisted_tier),
                "live_all_9_gates_passed": gate_res.all_9_gates_passed,
                "live_rejection_reasons": gate_res.rejection_reasons,
                "evaluator_version": "ClaimGateEvaluator_v3.2",
                "persisted_tier": persisted_tier,
            }

            claims_output.append({
                "id": str(c.id),
                "subject": c.subject or "General",
                "predicate": c.predicate or "specifies",
                "object": c.object or "",
                "claim_text": c.claim_text,
                "status": status_val,
                "trust_score": float(score),
                "validity": str(validity),
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "gates": gate_res.gates,
                "all_9_gates_passed": (persisted_tier == "AUTOMATED_CERTIFIED"),
                "is_canonical": is_canon,
                "agent_accessible": is_canon,
                "certification_tier": persisted_tier,
                "rejection_reasons": [] if persisted_tier == "AUTOMATED_CERTIFIED" else gate_res.rejection_reasons,
                "revalidation_audit": revalidation_audit,
            })

    return {
        "source": {
            "id": str(src.id),
            "name": src.name,
            "source_type": src.source_type,
            "authority_level": src.authority_level,
            "status": src.status.value if hasattr(src.status, "value") else str(src.status),
            "created_at": src.created_at.isoformat() if src.created_at else None
        },
        "documents": docs_output,
        "claims": claims_output,
        "conflicts": conflicts_list,
        "total_documents": len(docs_output),
        "total_claims": len(claims_output),
        "total_conflicts": len(conflicts_list)
    }


@router.get("/{source_id}/blast-radius")
async def get_source_blast_radius(
    source_id: uuid.UUID,
    visible_ids=Depends(workspace_claim_ids),
    scope=Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """Calculate the blast radius of deleting or decommissioning a connector."""
    from sqlalchemy import or_, select
    from sqlalchemy.orm import selectinload
    from app.db.models.claim import Claim
    from app.db.models.claim_conflict import ClaimConflict
    from app.db.models.document import Document

    src = await db.get(DataSource, source_id)
    if not src or src.organization_id != scope[0]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Connector source not found.")

    res_docs = await db.execute(select(Document).where(Document.source_id == source_id, Document.organization_id == scope[0],
               Document.folder_id.in_(FolderService(db, scope[1]).folder_ids(scope[0]))).options(selectinload(Document.versions)))
    docs = res_docs.scalars().all()
    if not docs:
        raise HTTPException(404, "Source not found.")

    version_ids = []
    for d in docs:
        for v in (d.versions or []):
            version_ids.append(v.id)

    claims_count = 0
    sample_claims = []
    conflicts_count = 0

    if version_ids:
        res_claims = await db.execute(select(Claim).where(Claim.id.in_(visible_ids)).where(Claim.document_version_id.in_(version_ids)))
        claims = res_claims.scalars().all()
        claims_count = len(claims)
        sample_claims = [c.claim_text for c in claims[:3]]
        claim_ids = [c.id for c in claims]

        if claim_ids:
            res_conflicts = await db.execute(
                select(ClaimConflict).where(conflict_scope(visible_ids)).where(
                    or_(
                        ClaimConflict.claim_a_id.in_(claim_ids),
                        ClaimConflict.claim_b_id.in_(claim_ids),
                    )
                )
            )
            conflicts = res_conflicts.scalars().all()
            conflicts_count = len(conflicts)

    return {
        "id": str(src.id),
        "name": src.name,
        "source_type": src.source_type,
        "authority_level": src.authority_level,
        "documents_count": len(docs),
        "claims_count": claims_count,
        "conflicts_count": conflicts_count,
        "sample_documents": [d.title for d in docs[:4]],
        "sample_claims": sample_claims,
    }


@router.delete("/{source_id}")
async def delete_or_decommission_source(
    source_id: uuid.UUID,
    mode: str = Query("archive", description="'archive' (soft decommission) or 'permanent' (hard purge)"),
    actor=Depends(active_member),
    visible_ids=Depends(workspace_claim_ids),
    scope=Depends(folder_scope),
    db: AsyncSession = Depends(get_db),
):
    """
    Delete or decommission a data source connector:
    - mode='archive': Soft decommission. Marks source and documents as inactive, deprecates claims.
    - mode='permanent': Hard purge. Permanently erases the connector and documents.
    """
    from sqlalchemy import or_, select
    from sqlalchemy.orm import selectinload
    from app.db.enums import ClaimStatus, ConflictStatus, RecordStatus
    from app.db.models.claim import Claim
    from app.db.models.claim_conflict import ClaimConflict
    from app.db.models.document import Document

    user_name, user_role, user_id = actor.name, normalize_role_str(actor.role), actor.id
    mode_clean = (mode or "archive").lower().strip()
    if mode_clean not in ("archive", "permanent"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid mode. Must be 'archive' or 'permanent'."
        )

    if mode_clean == "permanent" and (user_role or "").lower() != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permanent purge is restricted exclusively to Organization Administrators / CEO personas."
        )

    # Acquire source:<id> advisory lock FIRST before loading source and authoritative document inventory.
    # Prevents concurrent document creation/attachment from sneaking in and being cascaded without cleanup intent.
    from app.services.document_lifecycle import lock_documents, lock_source, locked_get

    await lock_source(db, source_id)
    src = await locked_get(db, DataSource, source_id)
    if not src or src.organization_id != scope[0]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Connector source not found.")

    activity_service = ActivityService(db)
    source_name = src.name
    org_id = src.organization_id

    res_docs = await db.execute(
        select(Document)
        .where(Document.source_id == source_id)
        .options(selectinload(Document.versions))
        .execution_options(populate_existing=True)
    )
    docs = res_docs.scalars().all()
    folders = set(await db.scalars(FolderService(db, scope[1]).folder_ids(scope[0])))
    if not docs:
        if src.workspace_id != scope[1]:
            raise HTTPException(404, "Source not found.")
    elif any(d.organization_id != scope[0] or d.folder_id not in folders for d in docs):
        raise HTTPException(404, "Source not found.")
    for doc in docs:
        await require_isolated_document(db, doc.id, visible_ids)
    # Lock all authoritative documents in ascending UUID order before mutating/cancelling/purging.
    doc_ids = [d.id for d in docs]
    if doc_ids:
        await lock_documents(db, doc_ids)
    version_ids = [v.id for d in docs for v in (d.versions or [])]

    claims = []
    if version_ids:
        res_claims = await db.execute(select(Claim).where(Claim.document_version_id.in_(version_ids)))
        claims = res_claims.scalars().all()

    claim_ids = [c.id for c in claims]
    conflicts = []
    if claim_ids:
        res_cfl = await db.execute(
            select(ClaimConflict).where(
                or_(ClaimConflict.claim_a_id.in_(claim_ids), ClaimConflict.claim_b_id.in_(claim_ids))
            )
        )
        conflicts = res_cfl.scalars().all()

    if mode_clean == "archive":
        from app.services.document_lifecycle import lock_documents, locked_get
        doc_ids = [d.id for d in docs]
        if doc_ids:
            await lock_documents(db, doc_ids)
        src.status = RecordStatus.INACTIVE
        for doc_id in doc_ids:
            fresh_d = await locked_get(db, Document, doc_id)
            if fresh_d is not None:
                fresh_d.status = RecordStatus.INACTIVE
        for c in claims:
            c.status = ClaimStatus.SUPERSEDED
        for cfl in conflicts:
            cfl.resolution_status = ConflictStatus.DISMISSED

        await activity_service.log_activity(
            organization_id=org_id,
            user_id=user_id,
            user_name=user_name,
            user_role=user_role,
            action_type="CONNECTOR_DECOMMISSIONED",
            target_type="data_source",
            target_id=str(source_id),
            target_title=source_name,
            domain="Engineering & Platform",
            details={
                "mode": "archive",
                "documents_affected": len(docs),
                "claims_deprecated": len(claims),
                "conflicts_resolved": len(conflicts),
            },
        )
        await db.commit()
        return {
            "status": "archived",
            "message": f"Connector '{source_name}' successfully decommissioned. {len(claims)} claims deprecated.",
            "source_id": str(source_id),
            "mode": "archive",
            "documents_affected": len(docs),
            "claims_affected": len(claims),
            "conflicts_resolved": len(conflicts),
        }

    else:
        from sqlalchemy import delete as sa_delete
        from datetime import datetime, timezone
        from app.db.enums import IngestionJobStatus
        from app.db.models.ingestion_job import IngestionJob
        from app.services.document_integrity import create_cleanup_intent, process_pending_cleanup_intent
        from app.services.document_lifecycle import lock_documents
        from app.workers.ingestion_worker import ACTIVE_INFLIGHT_STATUSES, STORAGE_UPLOADS_DIR
        from app.ingestion.document_engine.storage import CANONICAL_ARTIFACTS_DIR

        doc_ids = [d.id for d in docs]
        if doc_ids:
            await lock_documents(db, doc_ids)
            active_job_statuses = (IngestionJobStatus.QUEUED.value, *ACTIVE_INFLIGHT_STATUSES)
            now_utc = datetime.now(timezone.utc)
            jobs_res = await db.execute(
                select(IngestionJob)
                .where(
                    IngestionJob.document_id.in_(doc_ids),
                    IngestionJob.status.in_(active_job_statuses),
                )
                .with_for_update()
            )
            for job_row in jobs_res.scalars().all():
                job_row.status = IngestionJobStatus.CANCELLED.value
                job_row.stage = IngestionJobStatus.CANCELLED.value
                job_row.error = "Cancelled due to permanent data source purge."
                job_row.completed_at = now_utc
                job_row.updated_at = now_utc

        cleanup_intent_ids = []
        for did in sorted(doc_ids, key=str):
            intent = await create_cleanup_intent(
                db,
                document_id=did,
                organization_id=org_id,
                storage_scopes=("uploads", "canonical"),
            )
            cleanup_intent_ids.append(intent.id)

        await activity_service.log_activity(
            organization_id=org_id,
            user_id=user_id,
            user_name=user_name,
            user_role=user_role,
            action_type="CONNECTOR_PURGED",
            target_type="data_source",
            target_id=str(source_id),
            target_title=source_name,
            domain="Engineering & Platform",
            details={
                "mode": "permanent",
                "documents_purged": len(docs),
                "claims_purged": len(claims),
                "conflicts_purged": len(conflicts),
                "cleanup_intent_ids": [str(cid) for cid in cleanup_intent_ids],
            },
        )
        # Composite FK on connector_sync_runs uses ON DELETE RESTRICT to block accidental cascades.
        # Explicit admin permanent purge removes operational run rows after recording the audit entry.
        await db.execute(sa_delete(ConnectorSyncRun).where(ConnectorSyncRun.source_id == source_id))
        await db.delete(src)
        await db.commit()

        cleanup_errors: list[str] = []
        for cid in cleanup_intent_ids:
            cres = await process_pending_cleanup_intent(
                db,
                cid,
                uploads_dir=STORAGE_UPLOADS_DIR,
                canonical_dir=CANONICAL_ARTIFACTS_DIR,
            )
            if cres.get("cleanup_errors"):
                cleanup_errors.extend(cres["cleanup_errors"])
        return {
            "status": "deleted",
            "message": f"Connector '{source_name}' permanently purged from database.",
            "source_id": str(source_id),
            "mode": "permanent",
            "documents_affected": len(docs),
            "claims_affected": len(claims),
            "conflicts_resolved": len(conflicts),
            "cleanup_intent_ids": [str(cid) for cid in cleanup_intent_ids],
            "cleanup_status": "pending_cleanup" if cleanup_errors else "complete",
            "cleanup_errors": cleanup_errors,
        }


@router.get("/{source_id}/test-connection", response_model=ConnectionTestResult)
@router.post("/{source_id}/test-connection", response_model=ConnectionTestResult)
async def test_existing_source_connection_endpoint(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(source_access(Permission.SOURCES_MANAGE)),
):
    """Layer 2 Connectivity Verification: Verifies live connection to an already registered data source."""
    engine = SyncEngine(db)
    source = await engine.source_repo.get_by_id(source_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Data source {source_id} not found.")

    if _is_mongodb_source_type(source.source_type):
        # Honest fail-closed containment without destroying stored credentials or synced evidence.
        source.health_status = "blocked"
        source.health_verified_revision = int(getattr(source, "config_revision", 1) or 1)
        await db.commit()
        return ConnectionTestResult(
            success=False,
            status="blocked",
            message=MONGODB_EGRESS_CONTAINMENT_MESSAGE,
            details={"containment": "egress_unqualified"},
        )

    try:
        connector = engine.get_connector_for_source(source)
        if hasattr(connector, "test_connection"):
            res = await connector.test_connection()
            safe_details = EncryptionService.redact_credentials(res.get("details", {}))
            success = bool(res.get("success", False))
            res_status = str(res.get("status", "ok" if success else "error"))
            # Persist server-derived health bound to the tested config_revision!
            source.health_status = "healthy" if success else (res_status if res_status in ("blocked", "unverified", "error") else "error")
            source.health_verified_revision = int(getattr(source, "config_revision", 1) or 1)
            cfg = dict(source.connection_config or {})
            if success:
                cfg["connection_status"] = "connected"
                cfg["last_error"] = None
            elif res_status in ("error", "blocked"):
                cfg["connection_status"] = "failed"
            source.connection_config = cfg
            await db.commit()
            return ConnectionTestResult(
                success=success,
                status=res_status,
                message=res.get("message", "Connection verification completed."),
                details=safe_details,
            )
        return ConnectionTestResult(
            success=False,
            status="unverified",
            message=f"Live connectivity verification is not implemented for connector '{source.source_type}'.",
            details={"source_id": str(source.id), "source_type": source.source_type},
        )
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.error(
            "Connection test failed for source %s (correlation_id=%s, error_type=%s)",
            source_id,
            correlation_id,
            type(e).__name__,
        )
        return ConnectionTestResult(
            success=False,
            status="error",
            message=f"Connection test failed (reference ID: {correlation_id}).",
            details={"error_code": "connection_test_error", "correlation_id": correlation_id},
        )


@router.get("/{source_id}/native-assets", response_model=list[RawSourceAsset])
async def fetch_native_assets_preview(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(source_access(Permission.SOURCES_MANAGE)),
):
    """Layer 2 Native Payload Extraction: Retrieves un-flattened raw assets with locators."""
    engine = SyncEngine(db)
    try:
        return await engine.fetch_native_assets(source_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.error("Source operation failed (correlation_id=%s, error_type=%s)", correlation_id, type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Source operation failed (reference ID: {correlation_id}).",
        )


@router.get("/{source_id}/envelopes")
async def fetch_canonical_envelopes_endpoint(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(source_access(Permission.SOURCES_MANAGE)),
):
    """Layer 3 Canonical Source Envelopes: Retrieves standardized, sealed multi-tenant envelopes."""
    engine = SyncEngine(db)
    try:
        envelopes = await engine.fetch_canonical_envelopes(source_id)
        return [env.to_dict() for env in envelopes]
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.error("Source operation failed (correlation_id=%s, error_type=%s)", correlation_id, type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Source operation failed (reference ID: {correlation_id}).",
        )


@router.get("/{source_id}/envelopes-preview")
async def fetch_envelopes_routing_preview(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(source_access(Permission.SOURCES_MANAGE)),
):
    """Layer 3 Routing Preview: Evaluates type detection and resolves Layer 4 target parsers."""
    from app.ingestion.dispatcher import global_envelope_router
    engine = SyncEngine(db)
    try:
        envelopes = await engine.fetch_canonical_envelopes(source_id)
        return await global_envelope_router.batch_dispatch(envelopes)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.error("Source operation failed (correlation_id=%s, error_type=%s)", correlation_id, type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Source operation failed (reference ID: {correlation_id}).",
        )


@router.get("/router/telemetry")
async def get_router_telemetry_endpoint(
    scope=Depends(workspace_access(Permission.SOURCES_READ)),
):
    # Process telemetry has no tenant ownership.
    raise HTTPException(404, "Workspace telemetry unavailable.")


@router.get("/{source_id}/parsed-evidence")
async def fetch_parsed_evidence_endpoint(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(source_access(Permission.SOURCES_MANAGE)),
):
    """Layer 4 Parsed Evidence Extraction: Routes canonical envelopes to specialized parsers and returns structured evidence."""
    from app.ingestion.dispatcher import global_envelope_router
    engine = SyncEngine(db)
    try:
        envelopes = await engine.fetch_canonical_envelopes(source_id)
        dispatch_bundle = await global_envelope_router.batch_dispatch(envelopes)
        return {
            "source_id": str(source_id),
            "total_assets": len(envelopes),
            "evidence_results": dispatch_bundle.get("results", []),
            "routing_decisions": dispatch_bundle.get("routing_decisions", []),
            "telemetry": dispatch_bundle.get("telemetry", {}),
        }
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.error("Source operation failed (correlation_id=%s, error_type=%s)", correlation_id, type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Source operation failed (reference ID: {correlation_id}).",
        )


@router.get("/{source_id}/extract-candidates")
async def extract_and_verify_candidates_endpoint(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(source_access(Permission.SOURCES_MANAGE)),
):
    """Layer 5 Candidate Extraction & Source-Aware Verification: Extracts and validates candidate claims across evidence plugins."""
    from app.ingestion.dispatcher import global_envelope_router
    from app.extraction.pipeline import global_extraction_pipeline
    from app.ingestion.parsers.evidence_model import ParsedEvidenceResult

    engine = SyncEngine(db)
    try:
        envelopes = await engine.fetch_canonical_envelopes(source_id)
        layer5_results = []

        for env in envelopes:
            # 1. Parse into Layer 4 Evidence
            raw_evidence = await global_envelope_router.dispatch(env)
            if isinstance(raw_evidence, dict) and "units" not in raw_evidence:
                continue

            # Convert to ParsedEvidenceResult if dict
            if isinstance(raw_evidence, dict):
                evidence_obj = ParsedEvidenceResult.model_validate(raw_evidence)
            else:
                evidence_obj = raw_evidence

            # 2. Run through Layer 5 Candidate Extraction & Verification Pipeline
            res5 = await global_extraction_pipeline.process_envelope(env, evidence_obj)
            layer5_results.append(res5.to_dict())

        return {
            "source_id": str(source_id),
            "total_assets_processed": len(envelopes),
            "total_claims_extracted": sum(r["claims_extracted"] for r in layer5_results),
            "total_claims_verified": sum(r["claims_verified"] for r in layer5_results),
            "total_claims_rejected": sum(r["claims_rejected"] for r in layer5_results),
            "extraction_results": layer5_results,
        }
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.error("Source operation failed (correlation_id=%s, error_type=%s)", correlation_id, type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Source operation failed (reference ID: {correlation_id}).",
        )





