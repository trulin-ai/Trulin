import logging
from sqlalchemy import text
from app.db.database import engine

logger = logging.getLogger(__name__)


async def init_db_schema(*, allow_legacy_dev_init: bool = False):
    """Legacy schema initializer — disabled by default (TR-011).

    Alembic (`alembic upgrade head`) is the sole supported schema migration path.
    Outside explicit development opt-in, this function fails closed with
    RuntimeError so it can never mask failed migrations or silently create a
    drifted schema.
    """
    from app.core.config import settings

    if not settings.is_dev_env() or not allow_legacy_dev_init:
        raise RuntimeError(
            "init_db_schema() is disabled (TR-011): Alembic ('alembic upgrade head') "
            "is the sole supported schema migration path. Never invoke init_db_schema() "
            "in production or as a migration-failure fallback."
        )

    statements = [
        """
        CREATE TABLE IF NOT EXISTS user_activity_logs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            user_id UUID REFERENCES users(id) ON DELETE SET NULL,
            user_name VARCHAR(255) NOT NULL DEFAULT 'System',
            user_role VARCHAR(50) NOT NULL DEFAULT 'system',
            action_type VARCHAR(100) NOT NULL,
            target_type VARCHAR(100) NOT NULL,
            target_id VARCHAR(255),
            target_title VARCHAR(500),
            domain VARCHAR(100) NOT NULL DEFAULT 'General',
            details JSONB DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_activity_organization ON user_activity_logs(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_activity_user ON user_activity_logs(user_id);",
        "CREATE INDEX IF NOT EXISTS idx_activity_created_at ON user_activity_logs(created_at);",
        "CREATE INDEX IF NOT EXISTS idx_activity_action_type ON user_activity_logs(action_type);",
        "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS domain_whitelist JSONB DEFAULT '[]'::jsonb;",
        "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS allowed_auth_methods JSONB DEFAULT '[]'::jsonb;",
        "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS governance_config JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS setup_completed BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url TEXT;",
        "ALTER TABLE users ALTER COLUMN avatar_url TYPE TEXT;",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS title VARCHAR(100);",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS department VARCHAR(100);",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(50);",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS bio TEXT;",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS timezone VARCHAR(100);",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS user_preferences JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS active_session_id VARCHAR(255);",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active_device VARCHAR(255);",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS hashed_password VARCHAR(255);",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_verified BOOLEAN DEFAULT TRUE;",
        "ALTER TABLE users DROP CONSTRAINT IF EXISTS users_email_key;",
        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_users_org_email') THEN ALTER TABLE users ADD CONSTRAINT uq_users_org_email UNIQUE (organization_id, email); END IF; END $$;",
        "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS domain VARCHAR(100) DEFAULT 'General';",
        "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES users(id) ON DELETE SET NULL;",
        "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS connection_config JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS source_family VARCHAR(50) NOT NULL DEFAULT 'document';",
        "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS source_intent VARCHAR(50) NOT NULL DEFAULT 'governance_policy';",
        "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS scope_config JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE data_sources ADD COLUMN IF NOT EXISTS capabilities JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS domain VARCHAR(100) DEFAULT 'General';",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES users(id) ON DELETE SET NULL;",
        """
        CREATE TABLE IF NOT EXISTS folders (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            parent_id UUID,
            name VARCHAR(255) NOT NULL,
            depth INTEGER NOT NULL DEFAULT 0,
            is_system BOOLEAN NOT NULL DEFAULT FALSE,
            folder_type VARCHAR(50) NOT NULL DEFAULT 'general',
            icon VARCHAR(50),
            color VARCHAR(50),
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_folders_org_id UNIQUE (organization_id, id),
            CONSTRAINT chk_folders_depth CHECK (depth >= 0 AND depth <= 6)
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_folders_org_parent ON folders(organization_id, parent_id);",
        "CREATE INDEX IF NOT EXISTS idx_folders_org_depth ON folders(organization_id, depth);",
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'fk_folders_parent_same_tenant'
            ) THEN
                ALTER TABLE folders 
                ADD CONSTRAINT fk_folders_parent_same_tenant 
                FOREIGN KEY (organization_id, parent_id) 
                REFERENCES folders(organization_id, id) ON DELETE RESTRICT;
            END IF;
        END $$;
        """,
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS folder_id UUID REFERENCES folders(id) ON DELETE SET NULL;",
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS embedding JSONB;",
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(120);",
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS embedding_dim INTEGER;",
        "CREATE INDEX IF NOT EXISTS idx_documents_org_folder ON documents(organization_id, folder_id);",
        """
        CREATE TABLE IF NOT EXISTS chat_sessions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            user_id UUID REFERENCES users(id) ON DELETE SET NULL,
            user_name VARCHAR(255) NOT NULL DEFAULT 'Anonymous',
            user_role VARCHAR(50) NOT NULL DEFAULT 'developer',
            title VARCHAR(500) NOT NULL DEFAULT 'New Conversation',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_chat_sessions_org_user ON chat_sessions(organization_id, user_id);",
        "CREATE INDEX IF NOT EXISTS idx_chat_sessions_created_at ON chat_sessions(created_at);",
        "ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS workspace_id VARCHAR(100) DEFAULT 'all';",
        "ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS domain VARCHAR(100) DEFAULT 'global';",
        """
        CREATE TABLE IF NOT EXISTS chat_messages (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            session_id UUID NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            role VARCHAR(50) NOT NULL,
            content TEXT NOT NULL,
            metadata_json JSONB DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);",
        "CREATE INDEX IF NOT EXISTS idx_chat_messages_created_at ON chat_messages(created_at);",
        """
        CREATE TABLE IF NOT EXISTS webhook_subscriptions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            name VARCHAR(255) NOT NULL,
            url VARCHAR(1000) NOT NULL,
            channel_type VARCHAR(50) NOT NULL DEFAULT 'slack',
            min_liability_threshold_usd NUMERIC(12,2) NOT NULL DEFAULT 5000.0,
            trigger_on_block BOOLEAN NOT NULL DEFAULT TRUE,
            trigger_on_review BOOLEAN NOT NULL DEFAULT TRUE,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            secret_token VARCHAR(255),
            last_triggered_at TIMESTAMPTZ,
            last_status_code INTEGER,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_webhooks_organization ON webhook_subscriptions(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_webhooks_active ON webhook_subscriptions(organization_id, is_active);",
        """
        CREATE TABLE IF NOT EXISTS webhook_dispatch_logs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            webhook_id UUID NOT NULL REFERENCES webhook_subscriptions(id) ON DELETE CASCADE,
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            event_type VARCHAR(50) NOT NULL,
            liability_prevented_usd NUMERIC(12,2) NOT NULL DEFAULT 0.0,
            actor_id VARCHAR(100) NOT NULL DEFAULT 'system',
            verdict VARCHAR(50) NOT NULL,
            response_status INTEGER,
            response_body TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_dispatch_webhook ON webhook_dispatch_logs(webhook_id);",
        "CREATE INDEX IF NOT EXISTS idx_dispatch_org ON webhook_dispatch_logs(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_dispatch_created_at ON webhook_dispatch_logs(created_at);",
        """
        CREATE TABLE IF NOT EXISTS hitl_escalations (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            audit_id VARCHAR(100) NOT NULL,
            actor_id VARCHAR(100) NOT NULL,
            actor_role VARCHAR(100) NOT NULL,
            action_prompt TEXT NOT NULL,
            reasons JSONB DEFAULT '[]'::jsonb,
            category VARCHAR(100) NOT NULL DEFAULT 'Operational Triage',
            liability_prevented_usd NUMERIC(12,2) NOT NULL DEFAULT 0.0,
            status VARCHAR(50) NOT NULL DEFAULT 'PENDING',
            suggested_action TEXT,
            resolved_by_name VARCHAR(255),
            resolved_by_role VARCHAR(100),
            resolution_decision VARCHAR(50),
            resolution_notes TEXT,
            resolved_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_hitl_org ON hitl_escalations(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_hitl_status ON hitl_escalations(organization_id, status);",
        "CREATE INDEX IF NOT EXISTS idx_hitl_created_at ON hitl_escalations(created_at);",
        """
        CREATE TABLE IF NOT EXISTS decision_evaluations (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            audit_id VARCHAR(50) NOT NULL UNIQUE,
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            actor_id VARCHAR(100) NOT NULL,
            actor_role VARCHAR(50) NOT NULL DEFAULT 'support',
            decision_prompt TEXT NOT NULL,
            verdict VARCHAR(20) NOT NULL DEFAULT 'ALLOW',
            risk_level VARCHAR(20) NOT NULL DEFAULT 'LOW',
            reasons JSONB,
            preferred_source VARCHAR(255),
            suggested_action TEXT,
            context_items JSONB,
            audit_token VARCHAR(64) NOT NULL,
            execution_ms INTEGER NOT NULL DEFAULT 10,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_decision_evaluations_org ON decision_evaluations(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_decision_evaluations_audit_id ON decision_evaluations(audit_id);",
        "CREATE INDEX IF NOT EXISTS idx_decision_evaluations_verdict ON decision_evaluations(verdict);",
        "CREATE INDEX IF NOT EXISTS idx_decision_evaluations_created_at ON decision_evaluations(created_at);",
        "CREATE INDEX IF NOT EXISTS idx_decision_evaluations_actor ON decision_evaluations(actor_id);",
        """
        CREATE TABLE IF NOT EXISTS organization_invites (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            email VARCHAR(255) NOT NULL,
            role VARCHAR(50) NOT NULL DEFAULT 'developer',
            token VARCHAR(255) NOT NULL UNIQUE,
            invited_by_id UUID REFERENCES users(id) ON DELETE SET NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            status VARCHAR(50) NOT NULL DEFAULT 'pending',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_org_invites_org ON organization_invites(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_org_invites_token ON organization_invites(token);",
        "CREATE INDEX IF NOT EXISTS idx_org_invites_email ON organization_invites(email);",
        "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS conflicting_fields JSONB DEFAULT '[]'::jsonb;",
        "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS supporting_evidence JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS source_authority JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS applicable_scope JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS effective_dates JSONB DEFAULT '{}'::jsonb;",
        "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS reviewer_decision VARCHAR(50);",
        "ALTER TABLE claim_conflicts ADD COLUMN IF NOT EXISTS resolution_rationale TEXT;",
        "CREATE INDEX IF NOT EXISTS idx_conflicts_claim_a ON claim_conflicts(claim_a_id);",
        "CREATE INDEX IF NOT EXISTS idx_conflicts_claim_b ON claim_conflicts(claim_b_id);",
        "CREATE INDEX IF NOT EXISTS idx_conflicts_status ON claim_conflicts(resolution_status);",
        """
        CREATE TABLE IF NOT EXISTS ingestion_jobs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            document_version_id UUID REFERENCES document_versions(id) ON DELETE SET NULL,
            batch_id UUID,
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            workspace_id UUID,
            created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
            content_hash VARCHAR(64) NOT NULL,
            filename VARCHAR(500) NOT NULL,
            relative_path VARCHAR(1000),
            document_type VARCHAR(100) NOT NULL DEFAULT 'policy',
            source_family VARCHAR(50),
            source_intent VARCHAR(50),
            provider VARCHAR(50),
            use_mock BOOLEAN NOT NULL DEFAULT FALSE,
            status VARCHAR(30) NOT NULL DEFAULT 'QUEUED',
            stage VARCHAR(30) NOT NULL DEFAULT 'QUEUED',
            progress_percent INTEGER NOT NULL DEFAULT 0,
            units_total INTEGER NOT NULL DEFAULT 0,
            units_completed INTEGER NOT NULL DEFAULT 0,
            chunks_total INTEGER NOT NULL DEFAULT 0,
            chunks_completed INTEGER NOT NULL DEFAULT 0,
            claims_extracted INTEGER NOT NULL DEFAULT 0,
            claims_quarantined INTEGER NOT NULL DEFAULT 0,
            checkpoint_data JSONB NOT NULL DEFAULT '{}'::jsonb,
            error TEXT,
            retry_count INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 3,
            started_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_doc ON ingestion_jobs(document_id);",
        "CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_batch ON ingestion_jobs(batch_id);",
        "CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_org_hash ON ingestion_jobs(organization_id, content_hash);",
        "CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_status ON ingestion_jobs(status);",
        """
        CREATE TABLE IF NOT EXISTS mcp_agent_tokens (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name VARCHAR(255) NOT NULL,
            token_hash VARCHAR(64) NOT NULL UNIQUE,
            token_prefix VARCHAR(40) NOT NULL,
            agent_id VARCHAR(255) NOT NULL,
            role VARCHAR(50) NOT NULL DEFAULT 'developer',
            is_platform_operator BOOLEAN NOT NULL DEFAULT FALSE,
            allowed_tools JSONB NOT NULL DEFAULT '[]'::jsonb,
            scopes JSONB NOT NULL DEFAULT '[]'::jsonb,
            rate_limit_rpm INTEGER NOT NULL DEFAULT 60,
            max_sse_connections INTEGER NOT NULL DEFAULT 3,
            organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            workspace_id UUID REFERENCES folders(id) ON DELETE SET NULL,
            status VARCHAR(32) NOT NULL DEFAULT 'active',
            expires_at TIMESTAMPTZ,
            last_used_at TIMESTAMPTZ,
            created_by UUID,
            revoked_by UUID,
            revoked_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_mcp_agent_tokens_org ON mcp_agent_tokens(organization_id);",
        "ALTER TABLE mcp_agent_tokens ADD COLUMN IF NOT EXISTS created_by_token_id UUID;",
        "ALTER TABLE mcp_agent_tokens ADD COLUMN IF NOT EXISTS created_by_user_id UUID;",
        "CREATE INDEX IF NOT EXISTS idx_mcp_agent_tokens_created_by_tok ON mcp_agent_tokens(created_by_token_id);",
        """
        CREATE TABLE IF NOT EXISTS mcp_consumed_permits (
            jti VARCHAR(64) PRIMARY KEY,
            organization_id UUID NOT NULL,
            tool_name VARCHAR(255) NOT NULL,
            consumed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_mcp_consumed_permits_org ON mcp_consumed_permits(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_mcp_consumed_permits_exp ON mcp_consumed_permits(expires_at);",
        """
        CREATE TABLE IF NOT EXISTS mcp_rate_limit_windows (
            token_id VARCHAR(128) NOT NULL,
            window_start TIMESTAMPTZ NOT NULL,
            count INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (token_id, window_start)
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_mcp_rate_limit_window_start ON mcp_rate_limit_windows(window_start);",
        """
        CREATE TABLE IF NOT EXISTS mcp_telemetry_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID,
            tool_name VARCHAR(255) NOT NULL,
            client_type VARCHAR(120) NOT NULL DEFAULT 'REST Client',
            actor_id VARCHAR(255) NOT NULL DEFAULT 'mcp-agent',
            actor_role VARCHAR(64) NOT NULL DEFAULT 'support',
            simulated BOOLEAN NOT NULL DEFAULT FALSE,
            args_hash VARCHAR(64),
            verdict VARCHAR(64) NOT NULL DEFAULT 'ALLOW',
            trust_score DOUBLE PRECISION NOT NULL DEFAULT 0.90,
            latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
            error TEXT,
            response_summary TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """,
        "CREATE INDEX IF NOT EXISTS idx_mcp_telemetry_org ON mcp_telemetry_events(organization_id);",
        "CREATE INDEX IF NOT EXISTS idx_mcp_telemetry_tool ON mcp_telemetry_events(tool_name);",
        "CREATE INDEX IF NOT EXISTS idx_mcp_telemetry_created_at ON mcp_telemetry_events(created_at);",
    ]

    async with engine.begin() as conn:
        for stmt in statements:
            stmt_clean = stmt.strip()
            if stmt_clean:
                await conn.execute(text(stmt_clean))
    logger.info("Database schema initialized successfully.")
