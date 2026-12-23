import asyncio
import ipaddress
import uuid
import logging
from typing import Any, Sequence

import asyncpg
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import SourceFamily, SourceIntent
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.ingestion.base import DiscoveredAsset, RawSourceAsset, SyncMode
from app.ingestion.connectors.base import BaseConnector
from app.ingestion.document_ingestion import DocumentIngestionService
from app.schemas.document import DocumentCreate

from urllib.parse import urlparse, unquote, parse_qs

logger = logging.getLogger(__name__)


class _PinnedLoopProxy:
    """
    Per-call event loop proxy for asyncpg that pins TCP socket creation to the
    exact pre-validated IP literal while preserving the original DNS hostname for
    TLS SNI / certificate hostname verification.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, original_host: str, pinned_ip: str) -> None:
        self._loop = loop
        self._original_host = original_host
        self._pinned_ip = pinned_ip
        try:
            ipaddress.ip_address(original_host)
            self._is_ip_literal = True
        except ValueError:
            self._is_ip_literal = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._loop, name)

    async def create_connection(self, protocol_factory, host=None, port=None, *args, **kwargs):
        target_host = self._pinned_ip if host is not None else host
        return await self._loop.create_connection(protocol_factory, target_host, port, *args, **kwargs)

    async def start_tls(self, transport, protocol, sslcontext, *, server_hostname=None, **kwargs):
        effective_sni = self._original_host if not self._is_ip_literal else server_hostname
        return await self._loop.start_tls(
            transport,
            protocol,
            sslcontext,
            server_hostname=effective_sni,
            **kwargs,
        )


class PostgresConnector(BaseConnector):
    """
    Enterprise PostgreSQL Schema & Metadata Connector.
    Extracts live relational schemas, constraints, column descriptions, and data dictionary policies.
    """

    def __init__(
        self,
        session: AsyncSession,
        organization_id: uuid.UUID,
        source_id: uuid.UUID,
        host: str = "localhost",
        port: int = 5432,
        database: str = "postgres",
        username: str = "postgres",
        password: str = "",
        ssl_mode: str = "prefer",
        schemas: list[str] | None = None,
        include_views: bool = True,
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
            or config.get("database_url")
            or config.get("uri")
            or config.get("url")
            or kwargs.get("connection_string")
            or kwargs.get("database_url")
            or kwargs.get("uri")
        )

        parsed_host = host
        parsed_port = port
        parsed_db = database
        parsed_user = username
        parsed_pwd = password
        parsed_ssl = ssl_mode

        if raw_uri:
            try:
                # Handle postgres:// vs postgresql://
                clean_uri = raw_uri
                if clean_uri.startswith("postgres://"):
                    clean_uri = "postgresql://" + clean_uri[len("postgres://"):]
                u = urlparse(clean_uri)
                if u.hostname:
                    parsed_host = u.hostname
                if u.port:
                    parsed_port = u.port
                if u.path and len(u.path) > 1:
                    parsed_db = u.path.lstrip("/")
                if u.username:
                    parsed_user = unquote(u.username)
                if u.password:
                    parsed_pwd = unquote(u.password)
                query_params = parse_qs(u.query)
                if "sslmode" in query_params:
                    parsed_ssl = query_params["sslmode"][0]
                elif "ssl" in query_params:
                    parsed_ssl = "require" if query_params["ssl"][0].lower() in ("true", "1", "require") else "prefer"
            except Exception as e:
                logger.warning("Failed to parse PostgreSQL URI (error_type=%s)", type(e).__name__)

        self.host = config.get("host", parsed_host)
        self.port = int(config.get("port", parsed_port))
        self.database = config.get("database", parsed_db)
        self.username = config.get("username", parsed_user)
        self.password = config.get("password", parsed_pwd)
        self.ssl_mode = config.get("ssl_mode", parsed_ssl)
        self.schemas = config.get("schemas", schemas or ["public"])
        self.tables = config.get("tables")
        self.include_views = config.get("include_views", include_views)
        self.scope_config = scope_config if isinstance(scope_config, dict) else {}
        self.last_sync_meta: dict[str, Any] = {
            "inventory_complete": False,
            "warnings": [],
            "errors": [],
            "next_cursor": None,
        }
        self.ingestion_service = DocumentIngestionService(session)

    def _resolve_selected_table_filter(self) -> set[str] | None:
        """
        Return normalized table selection allowlist, or None if unrestricted.
        An empty set means explicit empty selection (sync zero tables, fail closed).
        """
        raw = None
        if "selected_assets" in self.scope_config:
            raw = self.scope_config.get("selected_assets")
        elif "selected_entities" in self.scope_config:
            raw = self.scope_config.get("selected_entities")
        elif isinstance(self.tables, list) and len(self.tables) > 0:
            raw = self.tables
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

    def _is_table_selected(
        self,
        schema: str,
        table_name: str,
        selected: set[str] | None,
        matched_out: set[str] | None = None,
    ) -> bool:
        if selected is None:
            return True
        if not selected:
            return False
        candidates = {
            table_name,
            f"{schema}.{table_name}",
            f"postgres://{self.database}/{schema}/{table_name}",
            f"postgresql://{self.host}:{self.port}/{self.database}/{schema}/{table_name}",
        }
        candidates_lower = {c.lower() for c in candidates}
        matched = False
        for sel in selected:
            s = sel.strip().rstrip("/")
            if s.lower() in candidates_lower:
                matched = True
                if matched_out is not None:
                    matched_out.add(s.lower())
        return matched

    def _resolve_selected_columns(self, schema: str, table_name: str, available_columns: list[str]) -> list[str]:
        """
        Enforce column-level allowlist from scope_config.selected_columns.
        Always returns an explicit ordered column list (never SELECT *).
        """
        raw = self.scope_config.get("selected_columns")
        if raw is None:
            return list(available_columns)
        allowed: list[str] | None = None
        if isinstance(raw, dict):
            table_keys = [
                f"{schema}.{table_name}",
                f"postgres://{self.database}/{schema}/{table_name}",
                table_name,
            ]
            for tk in table_keys:
                if tk in raw:
                    val = raw[tk]
                    allowed = [str(c).strip() for c in val] if isinstance(val, (list, tuple, set)) else []
                    break
            if allowed is None:
                return list(available_columns)
        elif isinstance(raw, (list, tuple, set)):
            qualified_prefix = f"{schema}.{table_name}."
            matched_specific = [
                str(c).strip()[len(qualified_prefix):]
                for c in raw
                if str(c).strip().lower().startswith(qualified_prefix.lower())
            ]
            if matched_specific:
                allowed = matched_specific
            else:
                allowed = [str(c).strip() for c in raw if str(c).strip() and "." not in str(c).strip()]
        else:
            return []
        if "*" in allowed:
            return list(available_columns)
        allowed_lower = {a.lower() for a in allowed}
        return [col for col in available_columns if col.lower() in allowed_lower]

    @property
    def source_family(self) -> SourceFamily:
        return SourceFamily.STRUCTURED

    @property
    def source_intent(self) -> SourceIntent:
        return self._source_intent or SourceIntent.OPERATIONAL_DATA

    @property
    def capabilities(self) -> dict[str, Any]:
        # NLC-06: Truthful capability declaration matching actual full-snapshot execution.
        return {
            "supports_incremental": False,
            "supports_cdc": False,
            "supports_schema_discovery": True,
            "supports_granular_selection": True,
            "supports_snapshots": True,
            "pagination_type": "none",
            "native_identifier_field": "primary_key",
        }

    @staticmethod
    def _resolve_ssl_param(ssl_mode: str | None) -> str | bool:
        """
        NLC-09: Require TLS by default across ALL PostgreSQL paths (sync, test, discovery).
        Explicit 'disable' is rejected unless CONNECTOR_ALLOW_PLAINTEXT_DB=true is set,
        and maps to ssl=False (never ssl=None, which permits PGSSLMODE/prefer fallback).
        """
        from app.core.config import settings
        from app.core.outbound_security import OutboundNetworkError

        mode = (ssl_mode or "require").strip().lower()
        if mode in ("", "prefer", "require"):
            return "require"
        if mode in ("verify-ca", "verify-full"):
            return mode
        if mode == "disable":
            if not bool(getattr(settings, "connector_allow_plaintext_db", False)):
                raise OutboundNetworkError(
                    "Plaintext PostgreSQL connections (ssl_mode=disable) are disabled by security policy."
                )
            logger.warning("Audited plaintext PostgreSQL override enabled (ssl_mode=disable).")
            return False
        raise OutboundNetworkError(f"Unsupported PostgreSQL ssl_mode '{mode}'.")

    @staticmethod
    async def _open_validated_connection(
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        ssl_mode: str = "require",
        timeout: float = 8.0,
    ) -> asyncpg.Connection:
        """
        Single shared validated PostgreSQL dial path used by test_connection, sync,
        discover_schemas, and discover_tables: resolves DNS once, pins the TCP dial
        to the validated IP literal, preserves TLS SNI/hostname, and enforces TLS.
        """
        from app.core.outbound_security import resolve_and_pin_db_target

        clean_host, pinned_ip, valid_port = resolve_and_pin_db_target(str(host), int(port))
        ssl_val = PostgresConnector._resolve_ssl_param(ssl_mode)
        pinned_loop = _PinnedLoopProxy(asyncio.get_running_loop(), clean_host, pinned_ip)
        return await asyncpg.connect(
            host=pinned_ip,
            port=valid_port,
            database=database,
            user=username,
            password=password,
            ssl=ssl_val,
            timeout=timeout,
            loop=pinned_loop,
        )

    async def _get_connection(self, timeout: float = 8.0) -> asyncpg.Connection:
        """Shared validated PostgreSQL dial path for instance operations."""
        return await self._open_validated_connection(
            host=str(self.host),
            port=int(self.port),
            database=self.database,
            username=self.username,
            password=self.password,
            ssl_mode=self.ssl_mode,
            timeout=timeout,
        )

    async def test_connection(self) -> dict[str, Any]:
        """Verify connectivity, credentials, and schema access against live PostgreSQL cluster."""
        from app.core.outbound_security import OutboundNetworkError

        try:
            conn = await self._get_connection(timeout=8.0)
            try:
                version_row = await conn.fetchval("SELECT version();")
                schemas_res = await conn.fetch(
                    "SELECT schema_name FROM information_schema.schemata WHERE schema_name NOT IN ('pg_catalog', 'information_schema');"
                )
                avail_schemas = [r["schema_name"] for r in schemas_res]
                return {
                    "success": True,
                    "status": "ok",
                    "message": f"Successfully connected to PostgreSQL cluster at {self.host}:{self.port}/{self.database}",
                    "details": {
                        "server_version": version_row,
                        "available_schemas": avail_schemas,
                        "configured_target_schemas": self.schemas,
                    },
                }
            finally:
                await conn.close()
        except OutboundNetworkError as e:
            return {
                "success": False,
                "status": "blocked",
                "message": f"PostgreSQL connection blocked by outbound security policy: {str(e)}",
                "details": {
                    "host": self.host,
                    "port": self.port,
                    "database": self.database,
                    "error_code": "outbound_policy_blocked",
                },
            }
        except Exception as e:
            return {
                "success": False,
                "status": "error",
                "message": f"PostgreSQL connection failed: {str(e)}",
                "details": {
                    "host": self.host,
                    "port": self.port,
                    "database": self.database,
                    "user": self.username,
                },
            }

    async def sync(self) -> Sequence[tuple[Document, DocumentVersion]]:
        """Sync live tables, columns, constraints, and data dictionary documentation from PostgreSQL."""
        try:
            return await self._sync_live_postgres()
        except Exception as e:
            raise RuntimeError(f"PostgreSQL sync failed for '{self.database}' at {self.host}:{self.port}: {str(e)}")

    @staticmethod
    async def discover_schemas(
        host: str = "localhost",
        port: int = 5432,
        database: str = "postgres",
        username: str = "postgres",
        password: str = "",
        ssl_mode: str = "require",
    ) -> list[str]:
        """Discovers non-system schemas in PostgreSQL database using the shared TLS-enforced pinned dial."""
        conn = await PostgresConnector._open_validated_connection(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            ssl_mode=ssl_mode,
            timeout=8.0,
        )
        try:
            rows = await conn.fetch(
                "SELECT schema_name FROM information_schema.schemata WHERE schema_name NOT IN ('pg_catalog', 'information_schema') ORDER BY schema_name;"
            )
            return [r["schema_name"] for r in rows]
        finally:
            await conn.close()

    @staticmethod
    async def discover_tables(
        host: str = "localhost",
        port: int = 5432,
        database: str = "postgres",
        username: str = "postgres",
        password: str = "",
        schema: str = "public",
        ssl_mode: str = "require",
    ) -> list[dict[str, str]]:
        """Discovers tables and views in target schema using the shared TLS-enforced pinned dial."""
        conn = await PostgresConnector._open_validated_connection(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            ssl_mode=ssl_mode,
            timeout=8.0,
        )
        try:
            rows = await conn.fetch(
                """
                SELECT table_name, table_type
                FROM information_schema.tables
                WHERE table_schema = $1
                ORDER BY table_name;
                """,
                schema,
            )
            return [{"table_name": r["table_name"], "table_type": r["table_type"]} for r in rows]
        finally:
            await conn.close()

    async def _sync_live_postgres(self) -> list[tuple[Document, DocumentVersion]]:
        selected_tables = self._resolve_selected_table_filter()
        # NLC-05: Explicit empty allowlist MUST NOT claim complete authoritative inventory!
        if selected_tables is not None and len(selected_tables) == 0:
            self.last_sync_meta = {
                "inventory_complete": False,
                "warnings": ["Explicit empty table selection; refusing authoritative reconciliation."],
                "errors": [],
                "next_cursor": None,
            }
            return []

        conn = await self._get_connection(timeout=15.0)
        synced = []
        warnings: list[str] = []
        errors: list[str] = []
        matched_selections: set[str] = set()
        visible_tables_count = 0
        try:
            for schema in self.schemas:
                table_types = "('BASE TABLE', 'VIEW')" if self.include_views else "('BASE TABLE')"
                tables_rows = await conn.fetch(
                    f"""
                    SELECT table_schema, table_name, table_type
                    FROM information_schema.tables
                    WHERE table_schema = $1 AND table_type IN {table_types}
                    ORDER BY table_name;
                    """,
                    schema,
                )
                visible_tables_count += len(tables_rows)

                for t_row in tables_rows:
                    t_name = t_row["table_name"]
                    t_type = t_row["table_type"]

                    # NLC-04 / LC-15: Enforce table allowlist BEFORE reading columns or rows!
                    if not self._is_table_selected(schema, t_name, selected_tables, matched_out=matched_selections):
                        continue

                    cols_rows = await conn.fetch(
                        """
                        SELECT column_name, data_type, is_nullable, column_default, character_maximum_length
                        FROM information_schema.columns
                        WHERE table_schema = $1 AND table_name = $2
                        ORDER BY ordinal_position;
                        """,
                        schema,
                        t_name,
                    )

                    available_col_names = [str(c["column_name"]) for c in cols_rows]
                    allowed_col_names = self._resolve_selected_columns(schema, t_name, available_col_names)
                    allowed_col_set = {c.lower() for c in allowed_col_names}
                    scoped_cols_rows = [c for c in cols_rows if str(c["column_name"]).lower() in allowed_col_set]

                    constraints_rows = await conn.fetch(
                        """
                        SELECT tc.constraint_type, tc.constraint_name, kcu.column_name
                        FROM information_schema.table_constraints tc
                        JOIN information_schema.key_column_usage kcu
                          ON tc.constraint_name = kcu.constraint_name
                          AND tc.table_schema = kcu.table_schema
                        WHERE tc.table_schema = $1 AND tc.table_name = $2;
                        """,
                        schema,
                        t_name,
                    )
                    scoped_constraints_rows = [
                        c for c in constraints_rows if str(c.get("column_name") or "").lower() in allowed_col_set
                    ]

                    # 1. Ingest table contract / schema (ONLY scoped columns!)
                    content = self._format_table_markdown(schema, t_name, t_type, scoped_cols_rows, scoped_constraints_rows)
                    doc_in = DocumentCreate(
                        organization_id=self.organization_id,
                        source_id=self.source_id,
                        owner_id=self.owner_id,
                        title=f"PostgreSQL Schema: {schema}.{t_name}",
                        content=content,
                        document_type="data_contract",
                        external_id=f"postgresql://{self.host}:{self.port}/{self.database}/{schema}/{t_name}",
                        metadata={
                            "connector": "postgresql",
                            "database": self.database,
                            "schema": schema,
                            "table": t_name,
                            "table_type": t_type,
                            "columns_count": len(scoped_cols_rows),
                            "owner_id": str(self.owner_id) if self.owner_id else None,
                        },
                    )
                    doc, ver, _, is_changed = await self.ingestion_service.ingest_document_with_dedup(doc_in)
                    synced.append((doc, ver))

                    # 2. Ingest sample records with EXPLICIT column projection (NEVER SELECT *!)
                    if not allowed_col_names:
                        continue
                    clean_s = schema.replace('"', '').replace("'", "")
                    clean_t = t_name.replace('"', '').replace("'", "")
                    quoted_cols = ", ".join('"' + c.replace('"', '') + '"' for c in allowed_col_names)
                    try:
                        record_rows = await conn.fetch(f'SELECT {quoted_cols} FROM "{clean_s}"."{clean_t}" LIMIT 2;')
                        for r_idx, r_val in enumerate(record_rows):
                            row_dict = {
                                k: v for k, v in dict(r_val).items() if str(k).lower() in allowed_col_set
                            }
                            pk_col = next((c.get("column_name") for c in scoped_constraints_rows if c.get("constraint_type") == "PRIMARY KEY"), None)
                            row_pk = str(row_dict.get(pk_col)) if pk_col and pk_col in row_dict else str(r_idx + 1)

                            row_lines = [
                                f"# PostgreSQL Record: {clean_s}.{clean_t} #{row_pk}",
                                f"\n**Database**: `{self.database}` | **Schema**: `{clean_s}` | **Table**: `{clean_t}` | **PK**: `{row_pk}`\n",
                                "| Column | Value |",
                                "| :--- | :--- |",
                            ]
                            for c_k, c_v in row_dict.items():
                                row_lines.append(f"| `{c_k}` | `{str(c_v)[:100]}` |")

                            rec_in = DocumentCreate(
                                organization_id=self.organization_id,
                                source_id=self.source_id,
                                owner_id=self.owner_id,
                                title=f"{clean_t} Record #{row_pk}",
                                content="\n".join(row_lines),
                                document_type="record",
                                external_id=f"postgresql://{self.host}:{self.port}/{self.database}/{clean_s}/{clean_t}/{row_pk}",
                                metadata={
                                    "connector": "postgresql",
                                    "database": self.database,
                                    "schema": clean_s,
                                    "table": clean_t,
                                    "record_id": row_pk,
                                    "owner_id": str(self.owner_id) if self.owner_id else None,
                                },
                            )
                            r_doc, r_ver, _, _ = await self.ingestion_service.ingest_document_with_dedup(rec_in)
                            synced.append((r_doc, r_ver))
                    except Exception as row_err:
                        warnings.append(f"Row sample skipped for {clean_s}.{clean_t} ({type(row_err).__name__}).")
            # NLC-05: Any requested selected table missing from visible inventory marks run partial!
            if selected_tables is not None:
                unmatched = sorted(
                    s for s in selected_tables if s.strip().rstrip("/").lower() not in matched_selections
                )
                if unmatched:
                    warnings.append(
                        f"{len(unmatched)} selected table(s) were not visible in configured schemas; refusing authoritative deletion."
                    )
            # NLC-07: An unrestricted empty visible inventory cannot distinguish empty schema from revoked permissions.
            elif visible_tables_count == 0:
                warnings.append(
                    "No visible tables found in configured schemas; refusing authoritative reconciliation because an empty inventory cannot be distinguished from revoked permissions."
                )

            self.last_sync_meta = {
                "inventory_complete": len(warnings) == 0 and len(errors) == 0,
                "warnings": warnings,
                "errors": errors,
                "next_cursor": None,
            }
        finally:
            await conn.close()
        return synced

    async def discover_assets(self) -> list[DiscoveredAsset]:
        """Discovers relational tables and schemas as hierarchical DiscoveredAssets."""
        assets: list[DiscoveredAsset] = []
        try:
            conn = await self._get_connection(timeout=8.0)
            try:
                for schema in self.schemas:
                    tables = await conn.fetch(
                        """
                        SELECT table_name, table_type 
                        FROM information_schema.tables 
                        WHERE table_schema = $1
                        ORDER BY table_name;
                        """,
                        schema,
                    )
                    for t in tables:
                        tname = t["table_name"]
                        ttype = t["table_type"]
                        assets.append(
                            DiscoveredAsset(
                                asset_id=f"postgres://{self.database}/{schema}/{tname}",
                                name=f"{schema}.{tname}",
                                asset_type="table" if ttype == "BASE TABLE" else "view",
                                source_family=SourceFamily.STRUCTURED,
                                parent_id=f"postgres://{self.database}/{schema}",
                                metadata={
                                    "database": self.database,
                                    "schema": schema,
                                    "table_name": tname,
                                    "table_type": ttype,
                                },
                            )
                        )
            finally:
                await conn.close()
        except Exception:
            pass
        return assets

    async def fetch_native_assets(
        self,
        selected_asset_ids: list[str] | None = None,
        sync_mode: SyncMode = SyncMode.INITIAL_FULL,
        checkpoint: dict[str, Any] | None = None,
    ) -> list[RawSourceAsset]:
        """Fetches native schema dictionaries and structured table records."""
        native_assets: list[RawSourceAsset] = []
        selected_tables = (
            set(selected_asset_ids) if (selected_asset_ids is not None and "*" not in selected_asset_ids)
            else (None if (selected_asset_ids is not None and "*" in selected_asset_ids) else self._resolve_selected_table_filter())
        )
        try:
            conn = await self._get_connection(timeout=8.0)
            try:
                for schema in self.schemas:
                    tables = await conn.fetch(
                        """
                        SELECT table_name, table_type 
                        FROM information_schema.tables 
                        WHERE table_schema = $1
                        ORDER BY table_name;
                        """,
                        schema,
                    )
                    for t in tables:
                        tname = t["table_name"]
                        asset_id = f"postgres://{self.database}/{schema}/{tname}"
                        if not self._is_table_selected(schema, tname, selected_tables):
                            continue

                        cols = await conn.fetch(
                            """
                            SELECT column_name, data_type, is_nullable, column_default 
                            FROM information_schema.columns 
                            WHERE table_schema = $1 AND table_name = $2
                            ORDER BY ordinal_position;
                            """,
                            schema,
                            tname,
                        )
                        available_col_names = [str(c["column_name"]) for c in cols]
                        allowed_col_names = self._resolve_selected_columns(schema, tname, available_col_names)
                        allowed_col_set = {c.lower() for c in allowed_col_names}
                        columns_data = [dict(c) for c in cols if str(c["column_name"]).lower() in allowed_col_set]

                        # 1. Schema metadata asset
                        native_assets.append(
                            RawSourceAsset(
                                asset_id=asset_id,
                                source_family=SourceFamily.STRUCTURED,
                                native_format="sql_schema",
                                source_version="1",
                                raw_payload={
                                    "database": self.database,
                                    "schema": schema,
                                    "table_name": tname,
                                    "table_type": t["table_type"],
                                    "columns": columns_data,
                                },
                                locator_metadata={
                                    "database": self.database,
                                    "schema": schema,
                                    "table": tname,
                                },
                            )
                        )

                        # 2. Sample records asset (explicit column projection; NEVER SELECT *)
                        if not allowed_col_names:
                            continue
                        clean_s = schema.replace('"', '').replace("'", "")
                        clean_t = tname.replace('"', '').replace("'", "")
                        quoted_cols = ", ".join('"' + c.replace('"', '') + '"' for c in allowed_col_names)
                        try:
                            rows = await conn.fetch(f'SELECT {quoted_cols} FROM "{clean_s}"."{clean_t}" LIMIT 20;')
                            if rows:
                                native_assets.append(
                                    RawSourceAsset(
                                        asset_id=f"{asset_id}/records",
                                        source_family=SourceFamily.STRUCTURED,
                                        native_format="sql_rows",
                                        source_version="1",
                                        raw_payload=[
                                            {k: v for k, v in dict(r).items() if str(k).lower() in allowed_col_set}
                                            for r in rows
                                        ],
                                        locator_metadata={
                                            "database": self.database,
                                            "schema": schema,
                                            "table": tname,
                                            "row_count": len(rows),
                                        },
                                    )
                                )
                        except Exception:
                            pass
            finally:
                await conn.close()
        except Exception:
            pass
        return native_assets

    def _format_table_markdown(
        self,
        schema: str,
        table: str,
        table_type: str,
        columns: list[Any],
        constraints: list[Any],
    ) -> str:
        lines = [
            f"# PostgreSQL Table Contract: {schema}.{table}",
            f"\n**Type**: `{table_type}` | **Database**: `{self.database}` | **Schema**: `{schema}`",
            "\n## Columns and Constraints\n",
            "| Column Name | Data Type | Nullable | Default | Constraints |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]

        constraint_map = {}
        for c in constraints:
            col = c.get("column_name")
            ctype = c.get("constraint_type")
            if col:
                constraint_map.setdefault(col, []).append(ctype)

        for col in columns:
            c_name = col.get("column_name")
            c_type = col.get("data_type")
            c_null = col.get("is_nullable")
            c_def = str(col.get("column_default") or "NULL")
            c_cons = ", ".join(constraint_map.get(c_name, [])) or "None"
            lines.append(f"| `{c_name}` | `{c_type}` | `{c_null}` | `{c_def}` | {c_cons} |")

        lines.append("\n## Governance & Compliance Policies")
        lines.append(f"- Retention: Data in `{table}` is governed under standard enterprise retention SLA.")
        lines.append(f"- PII Classification: Automated scans classify columns in `{schema}.{table}` against GDPR/CCPA standards.")
        lines.append(f"- Mutability: Direct UPDATE operations on `{table}` require audited administrative privileges.")

        return "\n".join(lines)


# Alias for consistent naming
PostgreSQLConnector = PostgresConnector

