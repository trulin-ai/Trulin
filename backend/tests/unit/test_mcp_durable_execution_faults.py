"""Fault-injection and concurrency tests for MCP durable execution intent ordering."""

import asyncio
import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db.models.mcp import McpExecutionRecord
from app.db.models.organization import Organization
from app.mcp import server as mcp_server
from app.schemas.mcp_auth import McpPrincipal


def _make_principal(org_id: uuid.UUID, tool_name: str, role: str = "admin") -> McpPrincipal:
    return McpPrincipal(
        token_id=str(uuid.uuid4()),
        agent_id="fault-test-agent",
        role=role,
        effective_role=role,
        simulated=False,
        is_platform_operator=False,
        organization_id=str(org_id),
        workspace_id=None,
        allowed_tools=[tool_name],
        scopes=["mcp:tools"],
        rate_limit_rpm=120,
        max_sse_connections=3,
        auth_source="mcp_token",
    )


async def _create_org(session: AsyncSession) -> Organization:
    org = Organization(
        id=uuid.uuid4(),
        name=f"MCP Fault Org {uuid.uuid4().hex[:6]}",
        slug=f"mcp-fault-{uuid.uuid4().hex[:10]}",
    )
    session.add(org)
    await session.commit()
    return org


@pytest.mark.asyncio
async def test_intent_persisted_before_handler_dispatch_and_succeeds():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_search_claims"
    events = []
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            principal = _make_principal(org.id, tool_name)

            async def fake_handler(session, args, principal=None):
                # Observe persisted IN_PROGRESS record from an INDEPENDENT connection BEFORE handler finishes!
                async with sf() as observer:
                    rows = (await observer.execute(
                        select(McpExecutionRecord).where(McpExecutionRecord.organization_id == org.id)
                    )).scalars().all()
                    assert len(rows) == 1
                    assert rows[0].status == "IN_PROGRESS"
                    assert rows[0].dispatched_at is not None
                events.append("handler_ran")
                return {"decision": "ALLOW", "items": []}

            with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: fake_handler}):
                res = await mcp_server.execute_mcp_tool(
                    tool_name, {"query": "refund"}, s, principal=principal, idempotency_key="idem-1"
                )
            assert res["decision"] == "ALLOW"
            assert events == ["handler_ran"]

        async with sf() as verify:
            recs = (await verify.execute(
                select(McpExecutionRecord).where(McpExecutionRecord.organization_id == org.id)
            )).scalars().all()
            assert len(recs) == 1
            assert recs[0].status == "SUCCEEDED"
            assert recs[0].verdict == "ALLOW"
            assert recs[0].completed_at is not None
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_intent_insert_failure_blocks_handler_completely():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_search_claims"
    invocations = 0
    try:
        async with sf() as s:
            missing_org = uuid.uuid4()
            principal = _make_principal(missing_org, tool_name)

            async def fake_handler(session, args, principal=None):
                nonlocal invocations
                invocations += 1
                return {"decision": "ALLOW"}

            with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: fake_handler}):
                with pytest.raises(RuntimeError, match="Audit persistence failed"):
                    await mcp_server.execute_mcp_tool(tool_name, {"query": "x"}, s, principal=principal)

        assert invocations == 0
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_handler_timeout_marks_reconciliation_required():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_search_claims"
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            principal = _make_principal(org.id, tool_name)

            async def slow_handler(session, args, principal=None):
                raise asyncio.TimeoutError("simulated network timeout")

            with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: slow_handler}):
                with pytest.raises(asyncio.TimeoutError):
                    await mcp_server.execute_mcp_tool(tool_name, {"query": "slow"}, s, principal=principal)

        async with sf() as verify:
            recs = (await verify.execute(
                select(McpExecutionRecord).where(McpExecutionRecord.organization_id == org.id)
            )).scalars().all()
            assert len(recs) == 1
            assert recs[0].status == "RECONCILIATION_REQUIRED"
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_handler_exception_marks_failed():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_search_claims"
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            principal = _make_principal(org.id, tool_name)

            async def failing_handler(session, args, principal=None):
                raise ValueError("bad input")

            with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: failing_handler}):
                with pytest.raises(ValueError, match="bad input"):
                    await mcp_server.execute_mcp_tool(tool_name, {"query": "bad"}, s, principal=principal)

        async with sf() as verify:
            recs = (await verify.execute(
                select(McpExecutionRecord).where(McpExecutionRecord.organization_id == org.id)
            )).scalars().all()
            assert len(recs) == 1
            assert recs[0].status == "FAILED"
            assert "ValueError" in (recs[0].error_summary or "")
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_outcome_persistence_failure_marks_reconciliation_required():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_search_claims"
    invocations = 0
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            principal = _make_principal(org.id, tool_name)

            async def ok_handler(session, args, principal=None):
                nonlocal invocations
                invocations += 1
                return {"decision": "ALLOW"}

            async def broken_audit(**kwargs):
                raise RuntimeError("audit DB down")

            with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: ok_handler}), \
                 patch.object(mcp_server, "persist_mcp_audit_event", side_effect=broken_audit):
                with pytest.raises(RuntimeError, match="requires reconciliation"):
                    await mcp_server.execute_mcp_tool(tool_name, {"query": "ok"}, s, principal=principal)

        assert invocations == 1
        async with sf() as verify:
            recs = (await verify.execute(
                select(McpExecutionRecord).where(McpExecutionRecord.organization_id == org.id)
            )).scalars().all()
            assert len(recs) == 1
            assert recs[0].status == "RECONCILIATION_REQUIRED"
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_concurrent_duplicate_permit_jti_dispatches_exactly_once():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_search_claims"
    invocations = 0
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
        principal = _make_principal(org.id, tool_name)
        shared_jti = f"jti-{uuid.uuid4().hex}"

        async def once_handler(session, args, principal=None):
            nonlocal invocations
            await asyncio.sleep(0.05)
            invocations += 1
            return {"decision": "ALLOW"}

        async def run_one():
            async with sf() as s:
                with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: once_handler}):
                    return await mcp_server.execute_mcp_tool(
                        tool_name, {"query": "dup"}, s, principal=principal, permit_jti=shared_jti
                    )

        results = await asyncio.gather(run_one(), run_one(), return_exceptions=True)
        successes = [r for r in results if isinstance(r, dict) and r.get("decision") == "ALLOW"]
        failures = [r for r in results if isinstance(r, mcp_server.DuplicateExecutionError)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert invocations == 1
        assert "IntegrityError" not in str(failures[0])
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_duplicate_idempotency_key_returns_controlled_error_without_redispatch():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_search_claims"
    invocations = 0
    org = None
    org_id = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            org_id = org.id
            principal = _make_principal(org_id, tool_name)

            async def fake_handler(session, args, principal=None):
                nonlocal invocations
                invocations += 1
                return {"decision": "ALLOW"}

            with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: fake_handler}):
                first = await mcp_server.execute_mcp_tool(
                    tool_name, {"query": "once"}, s, principal=principal, idempotency_key="same-idem-key"
                )
                assert first["decision"] == "ALLOW"
                with pytest.raises(mcp_server.DuplicateExecutionError):
                    await mcp_server.execute_mcp_tool(
                        tool_name, {"query": "once"}, s, principal=principal, idempotency_key="same-idem-key"
                    )
        assert invocations == 1
    finally:
        if org_id is not None:
            async with sf() as c:
                row = await c.get(Organization, org_id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_high_risk_exception_after_dispatch_marks_reconciliation_required():
    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    tool_name = "context_trust_intercept_tool_call"
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            principal = _make_principal(org.id, tool_name)

            async def uncertain_handler(session, args, principal=None):
                raise RuntimeError("connection reset after possible side effect")

            with patch.dict(mcp_server.TOOL_HANDLERS, {tool_name: uncertain_handler}):
                with pytest.raises(RuntimeError, match="possible side effect"):
                    await mcp_server.execute_mcp_tool(tool_name, {"tool_name": "refund"}, s, principal=principal)

        async with sf() as verify:
            recs = (await verify.execute(
                select(McpExecutionRecord).where(McpExecutionRecord.organization_id == org.id)
            )).scalars().all()
            assert len(recs) == 1
            assert recs[0].status == "RECONCILIATION_REQUIRED"
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_recover_abandoned_in_progress_records_marks_reconciliation_required():
    from datetime import datetime, timedelta, timezone

    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            stale = McpExecutionRecord(
                id=uuid.uuid4(),
                organization_id=org.id,
                actor_id="crashed-agent",
                actor_role="admin",
                tool_name="context_trust_intercept_tool_call",
                risk_tier="HIGH",
                args_hash="a" * 64,
                status="IN_PROGRESS",
                dispatched_at=datetime.now(timezone.utc) - timedelta(seconds=600),
                updated_at=datetime.now(timezone.utc) - timedelta(seconds=600),
            )
            fresh = McpExecutionRecord(
                id=uuid.uuid4(),
                organization_id=org.id,
                actor_id="active-agent",
                actor_role="admin",
                tool_name="context_trust_search_claims",
                risk_tier="LOW",
                args_hash="b" * 64,
                status="IN_PROGRESS",
                dispatched_at=datetime.now(timezone.utc),
            )
            s.add_all([stale, fresh])
            await s.commit()
            stale_id, fresh_id = stale.id, fresh.id

        async with sf() as rec_sess:
            count = await mcp_server.recover_abandoned_executions(
                rec_sess, stale_after_seconds=300, organization_id=org.id
            )
            await rec_sess.commit()
            assert count == 1

        async with sf() as check_sess:
            stale_row = await check_sess.get(McpExecutionRecord, stale_id)
            fresh_row = await check_sess.get(McpExecutionRecord, fresh_id)
            assert stale_row.status == "RECONCILIATION_REQUIRED"
            assert fresh_row.status == "IN_PROGRESS"
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_lifespan_startup_recovers_abandoned_executions():
    """IA-04: FastAPI lifespan() must automatically mark stale IN_PROGRESS MCP executions as RECONCILIATION_REQUIRED."""
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock

    from app import main as app_main

    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    org = None
    stale_id = None
    fresh_id = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            stale = McpExecutionRecord(
                id=uuid.uuid4(),
                organization_id=org.id,
                actor_id="lifespan-crashed-agent",
                actor_role="admin",
                tool_name="context_trust_intercept_tool_call",
                risk_tier="HIGH",
                args_hash="c" * 64,
                status="IN_PROGRESS",
                dispatched_at=datetime.now(timezone.utc) - timedelta(seconds=600),
                updated_at=datetime.now(timezone.utc) - timedelta(seconds=600),
            )
            fresh = McpExecutionRecord(
                id=uuid.uuid4(),
                organization_id=org.id,
                actor_id="lifespan-active-agent",
                actor_role="admin",
                tool_name="context_trust_search_claims",
                risk_tier="LOW",
                args_hash="d" * 64,
                status="IN_PROGRESS",
                dispatched_at=datetime.now(timezone.utc),
            )
            s.add_all([stale, fresh])
            await s.commit()
            stale_id, fresh_id = stale.id, fresh.id

        with (
            patch.object(app_main, "AsyncSessionLocal", sf),
            patch.object(app_main.scheduler, "start", lambda: None),
            patch.object(app_main.scheduler, "stop", lambda: None),
            patch.object(app_main.global_ingestion_worker, "start", lambda: None),
            patch.object(app_main.global_ingestion_worker, "stop", AsyncMock(return_value=None)),
        ):
            async with app_main.lifespan(app_main.app):
                pass

        async with sf() as check_sess:
            stale_row = await check_sess.get(McpExecutionRecord, stale_id)
            fresh_row = await check_sess.get(McpExecutionRecord, fresh_id)
            assert stale_row is not None and stale_row.status == "RECONCILIATION_REQUIRED"
            assert fresh_row is not None and fresh_row.status == "IN_PROGRESS"
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_long_running_active_heartbeat_protected_from_recovery():
    """IA-04: Legitimate long-running execution (>300s old dispatched_at) with fresh heartbeat stays IN_PROGRESS."""
    from datetime import datetime, timedelta, timezone

    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            old_ts = datetime.now(timezone.utc) - timedelta(seconds=900)
            active_long = McpExecutionRecord(
                id=uuid.uuid4(),
                organization_id=org.id,
                actor_id="long-running-agent",
                actor_role="admin",
                tool_name="context_trust_search_claims",
                risk_tier="LOW",
                args_hash="e" * 64,
                status="IN_PROGRESS",
                dispatched_at=old_ts,
                updated_at=old_ts,
            )
            s.add(active_long)
            await s.commit()
            rec_id = active_long.id

        # Heartbeat refreshes updated_at lease timestamp
        async with sf() as hb_sess:
            ok = await mcp_server.heartbeat_execution(hb_sess, rec_id)
            assert ok is True
            await hb_sess.commit()

        # Recovery sweep must NOT interrupt the active execution
        async with sf() as rec_sess:
            recovered = await mcp_server.recover_abandoned_executions(
                rec_sess, stale_after_seconds=300, organization_id=org.id
            )
            await rec_sess.commit()
            assert recovered == 0

        async with sf() as chk:
            row = await chk.get(McpExecutionRecord, rec_id)
            assert row is not None and row.status == "IN_PROGRESS"
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


@pytest.mark.asyncio
async def test_concurrent_recovery_skip_locked_transitions_once():
    """IA-04: Parallel recovery sweeps across independent sessions transition each stale record exactly once."""
    from datetime import datetime, timedelta, timezone

    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    org = None
    try:
        async with sf() as s:
            org = await _create_org(s)
            old_ts = datetime.now(timezone.utc) - timedelta(seconds=900)
            stale = McpExecutionRecord(
                id=uuid.uuid4(),
                organization_id=org.id,
                actor_id="crashed-concurrent-agent",
                actor_role="admin",
                tool_name="context_trust_intercept_tool_call",
                risk_tier="HIGH",
                args_hash="f" * 64,
                status="IN_PROGRESS",
                dispatched_at=old_ts,
                updated_at=old_ts,
            )
            s.add(stale)
            await s.commit()
            rec_id = stale.id

        async def _sweep():
            async with sf() as sess:
                n = await mcp_server.recover_abandoned_executions(
                    sess, stale_after_seconds=300, organization_id=org.id
                )
                await sess.commit()
                return n

        counts = await asyncio.gather(_sweep(), _sweep())
        assert sum(counts) == 1

        async with sf() as chk:
            row = await chk.get(McpExecutionRecord, rec_id)
            assert row is not None and row.status == "RECONCILIATION_REQUIRED"
    finally:
        if org is not None:
            async with sf() as c:
                row = await c.get(Organization, org.id)
                if row:
                    await c.delete(row)
                    await c.commit()
        await eng.dispose()


def test_ia06_sanitize_public_mcp_error_scrubs_infra_details():
    """IA-06: PermissionError/ValueError containing DB/path/trace details are scrubbed behind correlation IDs."""
    from app.api.v1.mcp import _sanitize_public_mcp_error

    safe = _sanitize_public_mcp_error(ValueError("Tool 'foo' not found."), "rpc")
    assert safe == "Tool 'foo' not found."

    leaked = _sanitize_public_mcp_error(
        ValueError("sqlalchemy error at postgresql://user:pass@db/trulin in /app/app/mcp/server.py"),
        "rpc",
    )
    assert "postgresql://" not in leaked
    assert "/app/" not in leaked
    assert "ref: rpc-" in leaked
