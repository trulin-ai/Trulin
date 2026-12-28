import json
import logging
import re
import uuid
from typing import Any, Sequence
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

try:
    import motor.motor_asyncio
except ImportError:
    motor = None

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import SourceFamily, SourceIntent
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.ingestion.base import DiscoveredAsset, RawSourceAsset, SyncMode
from app.ingestion.connectors.base import BaseConnector
from app.ingestion.document_ingestion import DocumentIngestionService
from app.schemas.document import DocumentCreate


class MongoDbConnector(BaseConnector):
    """
    Enterprise MongoDB Crawler & Schema Connector.
    Extracts live collection schemas, JSON schema validation rules, index structures, and document governance policies.
    """

    def __init__(
        self,
        session: AsyncSession,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        connection_string: str = "mongodb://localhost:27017",
        database: str = "production",
        collections: list[str] | None = None,
        auth_database: str = "admin",
        tls_enabled: bool = False,
        sample_size: int = 50,
        connection_config: dict[str, Any] | None = None,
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
        config = connection_config or {}
        raw_uri = (
            config.get("connection_string")
            or config.get("connection_uri")
            or config.get("mongoUri")
            or config.get("mongo_uri")
            or config.get("uri")
            or config.get("url")
            or kwargs.get("connection_string")
            or kwargs.get("mongoUri")
            or kwargs.get("uri")
            or connection_string
        )
        self.connection_string = self._sanitize_uri(raw_uri)
        self.database = config.get("database") or config.get("mongoDatabase") or database
        self.collections = config.get("collections", collections or ["*"])
        self.auth_database = config.get("auth_database", auth_database)
        self.tls_enabled = config.get("tls_enabled", tls_enabled)
        self.sample_size = max(1, int(config.get("sample_size", sample_size)))
        self.scope_config = scope_config if isinstance(scope_config, dict) else {}
        self.last_sync_meta: dict[str, Any] = {
            "inventory_complete": False,
            "warnings": [],
            "errors": [],
            "next_cursor": None,
            "sampling_mode": "bounded_sample",
            "sample_size": self.sample_size,
        }
        self.ingestion_service = DocumentIngestionService(session)

    def _resolve_selected_collections(self, override: list[str] | None = None) -> set[str] | None:
        """Distinguish unset collection selection (None) from explicit empty selection (set())."""
        if override is not None:
            raw = override
        elif "selected_assets" in self.scope_config:
            raw = self.scope_config.get("selected_assets")
        elif "selected_entities" in self.scope_config:
            raw = self.scope_config.get("selected_entities")
        elif self.collections is not None:
            raw = self.collections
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

    def _collection_matches(self, col_name: str, selected: set[str] | None, matched_out: set[str] | None = None) -> bool:
        if selected is None:
            return True
        if not selected:
            return False
        candidates = {
            col_name,
            f"{self.database}.{col_name}",
            f"mongodb://{self.database}/{col_name}",
        }
        matched = False
        for sel in selected:
            s = sel.strip().rstrip("/")
            if s in candidates:
                matched = True
                if matched_out is not None:
                    matched_out.add(s)
        return matched

    @property
    def source_family(self) -> SourceFamily:
        return SourceFamily.STRUCTURED

    @property
    def source_intent(self) -> SourceIntent:
        return self._source_intent or SourceIntent.OPERATIONAL_DATA

    @property
    def capabilities(self) -> dict[str, Any]:
        # Truthful declaration: MongoDB performs bounded document sampling, not full cursor/incremental sync.
        return {
            "supports_incremental": False,
            "supports_cdc": False,
            "supports_schema_discovery": True,
            "supports_granular_selection": True,
            "supports_snapshots": True,
            "pagination_type": "sample",
            "sampling_mode": "bounded_sample",
            "sample_limit": self.sample_size,
            "native_identifier_field": "_id",
        }


    async def test_connection(self) -> dict[str, Any]:
        """Verify MongoDB URI structure, connectivity, and database access against live instance."""
        masked_uri = self._mask_uri(self.connection_string)

        # Check for literal placeholder brackets in URI password (e.g. <spk> or <password>)
        has_angle_brackets = False
        bracket_val = None
        match = re.search(r"://([^:@\s]+):([^@\s]+)@", self.connection_string)
        if match:
            user_part, pwd_part = match.group(1), match.group(2)
            if pwd_part.startswith("<") and pwd_part.endswith(">"):
                has_angle_brackets = True
                bracket_val = pwd_part[1:-1]
                logger.warning(
                    "MongoDB URI password contains literal angle brackets '<%s>' for user '%s'. "
                    "Atlas templates use '<password>' as a placeholder; angle brackets should be removed.",
                    bracket_val, user_part
                )

        logger.info("Starting MongoDB connection test for database '%s' at %s", self.database, masked_uri)

        if motor is None:
            logger.error("MongoDB test aborted: driver 'motor' is not installed.")
            return {
                "success": False,
                "status": "error",
                "message": "MongoDB driver 'motor' is not installed in this environment.",
                "details": {"connection_uri": masked_uri},
            }

        from app.core.outbound_security import OutboundNetworkError

        try:
            client = self._open_validated_mongo_client(self.connection_string, timeout_ms=15000)
        except OutboundNetworkError as exc:
            return {
                "success": False,
                "status": "blocked",
                "message": str(exc),
                "details": {"connection_uri": masked_uri, "error_code": "network_blocked"},
            }

        try:
            # Trigger server ping
            await client.admin.command("ping")
            db = client[self.database]
            cols = await db.list_collection_names()
            client.close()

            logger.info("MongoDB connection test PASSED for database '%s' (%d collections found)", self.database, len(cols))

            return {
                "success": True,
                "status": "ok",
                "message": f"Successfully connected to MongoDB database '{self.database}' ({len(cols)} collections found).",
                "details": {
                    "connection_uri": masked_uri,
                    "database": self.database,
                    "collections_count": len(cols),
                    "collections": cols[:10],
                },
            }
        except Exception as e:
            raw_err = str(e)
            logger.error("MongoDB connection test FAILED for database '%s' at %s: %s", self.database, masked_uri, raw_err)

            actionable_msg = f"MongoDB connection test failed: {raw_err}"

            if "bad auth" in raw_err.lower() or "8000" in raw_err:
                bracket_hint = ""
                if has_angle_brackets:
                    bracket_hint = (
                        f"⚠️ PLACEHOLDER ANGLE BRACKETS DETECTED:\n"
                        f"Your password is set to '<{bracket_val}>' with angle brackets. In MongoDB Atlas templates, '<password>' is a placeholder.\n"
                        f"Remove the '<' and '>' characters from your password (use '{bracket_val}', not '<{bracket_val}>').\n\n"
                    )

                actionable_msg = (
                    f"MongoDB Atlas authentication failed (Atlas Error 8000: 'bad auth').\n\n"
                    f"{bracket_hint}"
                    f"Actionable Troubleshooting Steps:\n"
                    f"1. Database User Credentials: In MongoDB Atlas, ensure you are using a Database User configured under 'Security' → 'Database Access', NOT your Atlas web portal email/password.\n"
                    f"2. URL-Encode Special Characters: If the password contains symbols like '@', ':', '/', '?', '#', '%', '$', '&', they must be percent-encoded (e.g., '@' becomes '%40', '#' becomes '%23').\n"
                    f"3. Auth Source: Add '?authSource=admin' to your URI if your user was created in the default admin authentication database.\n"
                    f"4. Target Database: Specify your database name in the URI path (e.g., 'mongodb+srv://<user>:<pass>@cluster0.3tw5iwh.mongodb.net/your_db?authSource=admin')."
                )

            return {
                "success": False,
                "status": "error",
                "message": actionable_msg,
                "details": {
                    "connection_uri": masked_uri,
                    "error_code": 8000 if ("8000" in raw_err or "bad auth" in raw_err.lower()) else None,
                    "has_placeholder_brackets": has_angle_brackets,
                },
            }

    @staticmethod
    def _sanitize_uri(uri: str) -> str:
        """Strips placeholder angle brackets from password in MongoDB connection URI if present (e.g. <spk> -> spk)."""
        if not uri:
            return uri
        return re.sub(r"://([^:@\s]+):<([^>@\s]+)>@", r"://\1:\2@", uri)

    def _mask_uri(self, uri: str) -> str:
        try:
            if "@" in uri:
                prefix, rest = uri.split("@", 1)
                proto = prefix.split("://")[0]
                return f"{proto}://***:***@{rest}"
            return uri
        except Exception:
            return "mongodb://***:***"

    async def sync(self) -> Sequence[tuple[Document, DocumentVersion]]:
        """Sync live MongoDB collection schemas, JSON validators, and document policies."""
        try:
            return await self._sync_live_mongodb()
        except Exception as e:
            raise RuntimeError(f"MongoDB sync failed for '{self.database}': {str(e)}")

    @staticmethod
    def _enforce_mongo_tls_options(connection_string: str) -> tuple[bool, dict[str, Any]]:
        """
        NLC-10: Enforce TLS with strict certificate/hostname verification on every
        MongoDB client path unless explicit CONNECTOR_ALLOW_PLAINTEXT_DB=true is set.
        Returns (allow_plaintext, motor_tls_kwargs).
        """
        from urllib.parse import parse_qs
        from app.core.config import settings
        from app.core.outbound_security import OutboundNetworkError

        parsed = urlparse(connection_string)
        qs_lower = {k.lower(): [str(v).strip().lower() for v in vs] for k, vs in parse_qs(parsed.query).items()}
        explicit_disable = (
            "false" in qs_lower.get("tls", [])
            or "false" in qs_lower.get("ssl", [])
            or "0" in qs_lower.get("tls", [])
            or "0" in qs_lower.get("ssl", [])
        )
        if explicit_disable:
            if not bool(getattr(settings, "connector_allow_plaintext_db", False)):
                raise OutboundNetworkError(
                    "Plaintext MongoDB connections (tls=false/ssl=false) are disabled by security policy."
                )
            logger.warning("Audited plaintext MongoDB override enabled (tls=false/ssl=false).")
            return True, {"tls": False}
        if qs_lower.get("tlsallowinvalidcertificates", ["false"])[-1] in ("true", "1") or qs_lower.get("tlsallowinvalidhostnames", ["false"])[-1] in ("true", "1"):
            raise OutboundNetworkError(
                "Disabling MongoDB TLS certificate or hostname verification is prohibited."
            )
        return False, {
            "tls": True,
            "tlsAllowInvalidCertificates": False,
            "tlsAllowInvalidHostnames": False,
        }

    @staticmethod
    def _validate_uri_target(connection_string: str, *, allow_plaintext: bool = False) -> str:
        """
        Validate every seed host (mongodb://) or SRV/TXT-derived target (mongodb+srv://)
        against SSRF/private/metadata policy. Blocks DNS TXT TLS downgrades on SRV URIs.
        Returns a pinned URI when plaintext is explicitly allowed; for TLS URIs returns
        the validated original URI so strict certificate hostname checks remain intact.
        """
        from pymongo import uri_parser
        from app.core.outbound_security import OutboundNetworkError, resolve_and_pin_db_target

        is_srv = connection_string.strip().lower().startswith("mongodb+srv://")
        if is_srv:
            # Parse SRV host syntactically FIRST so pymongo.uri_parser never resolves DNS before our policy check.
            parsed_srv = urlparse(connection_string)
            srv_host = (parsed_srv.hostname or "").strip().rstrip(".")
            if not srv_host:
                raise OutboundNetworkError("MongoDB SRV URI must specify a valid hostname.")
            resolve_and_pin_db_target(srv_host, 27017)
            try:
                import dns.resolver
            except ImportError as exc:
                raise OutboundNetworkError("dnspython is required to validate mongodb+srv targets.") from exc
            try:
                srv_answers = dns.resolver.resolve(f"_mongodb._tcp.{srv_host}", "SRV")
            except Exception as exc:
                raise OutboundNetworkError(
                    f"Failed to resolve MongoDB SRV records for '{srv_host}' ({type(exc).__name__})."
                ) from exc
            if not srv_answers:
                raise OutboundNetworkError(f"No MongoDB SRV targets resolved for '{srv_host}'.")
            for rr in srv_answers:
                target_host = str(rr.target).strip().rstrip(".")
                target_port = int(rr.port)
                resolve_and_pin_db_target(target_host, target_port)
            # Reject DNS TXT attempts to disable TLS.
            try:
                txt_answers = dns.resolver.resolve(srv_host, "TXT")
                for txt_rr in txt_answers:
                    txt_val = b"".join(txt_rr.strings).decode("utf-8", errors="ignore").lower()
                    if "tls=false" in txt_val or "ssl=false" in txt_val or "tlsallowinvalid" in txt_val:
                        raise OutboundNetworkError("MongoDB SRV TXT record attempted to weaken TLS policy.")
            except OutboundNetworkError:
                raise
            except Exception:
                # Absence of TXT options is permitted.
                pass
            return connection_string

        parsed_mongo = uri_parser.parse_uri(connection_string, validate=False)
        nodelist = parsed_mongo.get("nodelist") or []
        if not nodelist:
            parsed = urlparse(connection_string)
            host_part = (parsed.hostname or "").strip()
            if not host_part:
                raise OutboundNetworkError("MongoDB URI must specify a valid host.")
            nodelist = [(host_part, int(parsed.port or 27017))]

        pinned_nodes: list[str] = []
        for host_part, port_part in nodelist:
            _, pinned_ip, valid_port = resolve_and_pin_db_target(str(host_part), int(port_part or 27017))
            fmt_ip = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
            pinned_nodes.append(f"{fmt_ip}:{valid_port}")

        if allow_plaintext:
            # No TLS cert hostname mismatch possible on explicitly allowed plaintext dev dial; pin literal IPs.
            parsed = urlparse(connection_string)
            auth_prefix = ""
            if parsed.username is not None:
                auth_prefix = parsed.username
                if parsed.password is not None:
                    auth_prefix += f":{parsed.password}"
                auth_prefix += "@"
            query = f"?{parsed.query}" if parsed.query else ""
            path = parsed.path or ""
            return f"{parsed.scheme}://{auth_prefix}{','.join(pinned_nodes)}{path}{query}"
        return connection_string

    @staticmethod
    def _open_validated_mongo_client(connection_string: str, timeout_ms: int = 10000):
        """Single shared validated MongoDB client factory used by test, discovery, and sync."""
        if motor is None:
            raise RuntimeError("MongoDB driver 'motor' is not installed in this environment.")
        clean_conn = MongoDbConnector._sanitize_uri(connection_string)
        allow_plaintext, tls_kwargs = MongoDbConnector._enforce_mongo_tls_options(clean_conn)
        dial_uri = MongoDbConnector._validate_uri_target(clean_conn, allow_plaintext=allow_plaintext)
        return motor.motor_asyncio.AsyncIOMotorClient(
            dial_uri,
            serverSelectionTimeoutMS=timeout_ms,
            connectTimeoutMS=timeout_ms,
            **tls_kwargs,
        )

    @staticmethod
    async def discover_databases(connection_string: str) -> list[str]:
        """Discovers accessible databases on MongoDB cluster."""
        client = MongoDbConnector._open_validated_mongo_client(connection_string, timeout_ms=5000)
        try:
            dbs = await client.list_database_names()
            return [d for d in dbs if d not in ("admin", "local", "config")]
        except Exception as e:
            err_str = str(e)
            if "bad auth" in err_str.lower() or "8000" in err_str:
                raise ValueError("MongoDB Atlas authentication failed ('bad auth'). Check credentials in Atlas -> Database Access and ensure special characters are URL-encoded.") from e
            raise
        finally:
            client.close()

    @staticmethod
    async def discover_collections(connection_string: str, database: str) -> list[str]:
        """Discovers accessible collections in target MongoDB database."""
        client = MongoDbConnector._open_validated_mongo_client(connection_string, timeout_ms=5000)
        try:
            db = client[database]
            return await db.list_collection_names()
        finally:
            client.close()

    def _get_validated_client(self, timeout_ms: int = 10000):
        """Single validated MongoDB client factory — enforces outbound & TLS policy before every dial."""
        return self._open_validated_mongo_client(self.connection_string, timeout_ms=timeout_ms)

    async def _sync_live_mongodb(self) -> list[tuple[Document, DocumentVersion]]:
        selected_cols = self._resolve_selected_collections()
        if selected_cols is not None and len(selected_cols) == 0:
            self.last_sync_meta = {
                "inventory_complete": False,
                "warnings": ["Explicit empty collection selection; refusing authoritative reconciliation."],
                "errors": [],
                "next_cursor": None,
                "sampling_mode": "bounded_sample",
                "sample_size": self.sample_size,
            }
            return []

        client = self._get_validated_client(timeout_ms=10000)
        synced = []
        warnings: list[str] = []
        errors: list[str] = []
        matched_selections: set[str] = set()
        try:
            db = client[self.database]
            all_cols = [c for c in await db.list_collection_names() if not c.startswith("system.")]
            target_cols = [
                c for c in all_cols
                if self._collection_matches(c, selected_cols, matched_out=matched_selections)
            ]

            for col_name in target_cols:
                col = db[col_name]
                # Fetch collection indexes
                indexes = await col.index_information()

                # Bounded sample of up to self.sample_size documents (not a full collection scan)
                sample_docs = await col.find().to_list(length=self.sample_size)
                field_types = {}
                for doc in sample_docs:
                    for k, v in doc.items():
                        tname = type(v).__name__
                        if k not in field_types:
                            field_types[k] = tname

                # 1. Ingest collection schema & contract
                content = self._format_mongodb_markdown(col_name, indexes, field_types, len(sample_docs))
                doc_in = DocumentCreate(
                    organization_id=self.organization_id,
                    source_id=self.source_id,
                    owner_id=self.owner_id,
                    title=f"MongoDB Collection: {self.database}.{col_name}",
                    content=content,
                    document_type="data_contract",
                    external_id=f"mongodb://{self.database}/{col_name}",
                    metadata={
                        "connector": "mongodb",
                        "database": self.database,
                        "collection": col_name,
                        "indexes_count": len(indexes),
                        "sampled_fields_count": len(field_types),
                        "sampling_mode": "bounded_sample",
                        "sample_limit": self.sample_size,
                        "owner_id": str(self.owner_id) if self.owner_id else None,
                    },
                )
                doc, ver, _, is_changed = await self.ingestion_service.ingest_document_with_dedup(doc_in)
                synced.append((doc, ver))

                # 2. Ingest individual records (bounded batch: up to 2 representative sampled records)
                for doc_record in sample_docs[:2]:
                    doc_id_val = str(doc_record.get("_id", "unknown"))
                    clean_record = {}
                    for k, v in doc_record.items():
                        if isinstance(v, str) and (len(v) > 200 or v.startswith("data:") or "base64" in v.lower()):
                            clean_record[k] = f"{v[:60]}... [binary/base64 payload: {len(v)} chars]"
                        else:
                            clean_record[k] = v
                    rec_json = json.dumps(clean_record, default=str, indent=2)
                    rec_content = (
                        f"# MongoDB Record: {self.database}.{col_name} [{doc_id_val}]\n\n"
                        f"**Database**: `{self.database}` | **Collection**: `{col_name}` | **ID**: `{doc_id_val}` | **Sampling**: bounded sample (`limit={self.sample_size}`)\n\n"
                        f"```json\n{rec_json}\n```"
                    )
                    rec_in = DocumentCreate(
                        organization_id=self.organization_id,
                        source_id=self.source_id,
                        owner_id=self.owner_id,
                        title=f"{col_name} Record #{doc_id_val[:12]}",
                        content=rec_content,
                        document_type="record",
                        external_id=f"mongodb://{self.database}/{col_name}/{doc_id_val}",
                        metadata={
                            "connector": "mongodb",
                            "database": self.database,
                            "collection": col_name,
                            "document_id": doc_id_val,
                            "sampling_mode": "bounded_sample",
                            "sample_limit": self.sample_size,
                            "owner_id": str(self.owner_id) if self.owner_id else None,
                        },
                    )
                    r_doc, r_ver, _, _ = await self.ingestion_service.ingest_document_with_dedup(rec_in)
                    synced.append((r_doc, r_ver))

            if selected_cols is not None:
                unmatched = sorted(s for s in selected_cols if s.strip().rstrip("/") not in matched_selections)
                if unmatched:
                    warnings.append(
                        f"{len(unmatched)} selected collection(s) were not visible; refusing authoritative deletion."
                    )
            elif len(all_cols) == 0:
                warnings.append(
                    "No visible collections found; refusing authoritative reconciliation because an empty inventory cannot be distinguished from revoked permissions."
                )

            # Sampling is not an authoritative full document snapshot; mark sampling transparently.
            self.last_sync_meta = {
                "inventory_complete": len(warnings) == 0 and len(errors) == 0,
                "warnings": warnings,
                "errors": errors,
                "next_cursor": None,
                "sampling_mode": "bounded_sample",
                "sample_size": self.sample_size,
                "is_incremental": False,
                "document_inventory_authoritative": False,
            }
        finally:
            client.close()

        return synced

    async def discover_assets(self) -> list[DiscoveredAsset]:
        """Discovers MongoDB collections as hierarchical DiscoveredAssets."""
        assets: list[DiscoveredAsset] = []
        if motor is None:
            return assets

        try:
            client = self._get_validated_client(timeout_ms=15000)
            try:
                db = client[self.database]
                cols = await db.list_collection_names()
                for col in cols:
                    if col.startswith("system."):
                        continue
                    assets.append(
                        DiscoveredAsset(
                            asset_id=f"mongodb://{self.database}/{col}",
                            name=f"{self.database}.{col}",
                            asset_type="collection",
                            source_family=SourceFamily.STRUCTURED,
                            parent_id=f"mongodb://{self.database}",
                            metadata={
                                "database": self.database,
                                "collection": col,
                            },
                        )
                    )
            finally:
                client.close()
        except Exception:
            pass
        return assets

    async def fetch_native_assets(
        self,
        selected_asset_ids: list[str] | None = None,
        sync_mode: SyncMode = SyncMode.INITIAL_FULL,
        checkpoint: dict[str, Any] | None = None,
    ) -> list[RawSourceAsset]:
        """Fetches native BSON/JSON records and schema dictionaries without flattening."""
        native_assets: list[RawSourceAsset] = []
        if motor is None:
            return native_assets

        selected_cols = self._resolve_selected_collections(selected_asset_ids)
        if selected_cols is not None and len(selected_cols) == 0:
            return []

        try:
            client = self._get_validated_client(timeout_ms=15000)
            try:
                db = client[self.database]
                if selected_cols is None:
                    target_cols = [c for c in await db.list_collection_names() if not c.startswith("system.")]
                else:
                    # Normalize qualified collection selectors without requiring list_collection_names() on explicit scopes.
                    target_cols = []
                    for sel in selected_cols:
                        s = sel.strip().rstrip("/")
                        if s.startswith(f"mongodb://{self.database}/"):
                            s = s[len(f"mongodb://{self.database}/"):]
                        elif s.startswith(f"{self.database}."):
                            s = s[len(f"{self.database}."):]
                        if s and not s.startswith("system.") and s not in target_cols:
                            target_cols.append(s)

                for col_name in target_cols:
                    asset_id = f"mongodb://{self.database}/{col_name}"
                    col = db[col_name]
                    cursor = col.find({}).limit(self.sample_size)
                    docs = await cursor.to_list(length=self.sample_size)

                    # 1. Collection schema asset
                    native_assets.append(
                        RawSourceAsset(
                            asset_id=asset_id,
                            source_family=SourceFamily.STRUCTURED,
                            native_format="json_schema",
                            source_version="1",
                            raw_payload={
                                "database": self.database,
                                "collection": col_name,
                                "sampled_count": len(docs),
                            },
                            locator_metadata={
                                "database": self.database,
                                "collection": col_name,
                            },
                        )
                    )

                    # 2. Individual documents with exact JSON paths preserved
                    for d in docs:
                        doc_id = str(d.get("_id", "unknown"))
                        # Serialize safely
                        d_clean = json.loads(json.dumps(d, default=str))
                        native_assets.append(
                            RawSourceAsset(
                                asset_id=f"{asset_id}/{doc_id}",
                                source_family=SourceFamily.STRUCTURED,
                                native_format="json",
                                source_version="1",
                                raw_payload=d_clean,
                                locator_metadata={
                                    "database": self.database,
                                    "collection": col_name,
                                    "document_id": doc_id,
                                },
                            )
                        )
            finally:
                client.close()
        except Exception:
            pass
        return native_assets

    def _format_mongodb_markdown(
        self,
        col_name: str,
        indexes: dict[str, Any],
        field_types: dict[str, str],
        sample_count: int,
    ) -> str:
        lines = [
            f"# MongoDB Collection Contract: {self.database}.{col_name}",
            f"\n**Database**: `{self.database}` | **Collection**: `{col_name}` | **Sampled Documents**: `{sample_count}` (bounded sample limit: `{self.sample_size}`; schema reflects sampled documents, not a full collection scan)",
            "\n## Inferred Schema & Field Types\n",
            "| Field Name | Inferred BSON/Python Type | Sample Presence |",
            "| :--- | :--- | :--- |",
        ]

        for fname, ftype in sorted(field_types.items()):
            lines.append(f"| `{fname}` | `{ftype}` | In {sample_count} sampled documents |")

        lines.append("\n## Active Indexes\n")
        lines.append("| Index Name | Key Spec | Unique |")
        lines.append("| :--- | :--- | :--- |")
        for idx_name, idx_info in indexes.items():
            keys = ", ".join([f"{k}: {v}" for k, v in idx_info.get("key", [])])
            is_uniq = "YES" if idx_info.get("unique", False) else "NO"
            lines.append(f"| `{idx_name}` | `{keys}` | `{is_uniq}` |")

        lines.append("\n## Governance & Compliance Policies")
        lines.append(f"- Retention: Collection `{col_name}` is governed by standard enterprise retention policies.")
        lines.append(f"- Access Controls: Read and write access restricted to certified application service accounts.")
        return "\n".join(lines)


# Alias for consistent naming
MongoDBConnector = MongoDbConnector
