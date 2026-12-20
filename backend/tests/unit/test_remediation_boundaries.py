from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core.config import settings
from app.services.sso_service import SSOService
from app.trust_engine.current import current_trust


def test_current_trust_respects_decline_ties_and_missing_history():
    now = datetime.now(timezone.utc)
    high = SimpleNamespace(calculated_at=now, overall_score=Decimal("0.95"))
    low = SimpleNamespace(calculated_at=now + timedelta(seconds=1), overall_score=Decimal("0.1"))
    assert current_trust([]) == 0
    assert current_trust([low, high]) == low.overall_score
    assert current_trust([high, low]) == low.overall_score
    low.calculated_at = now
    assert current_trust([high, low]) == low.overall_score
    assert high.overall_score == Decimal("0.95")


@pytest.mark.asyncio
@pytest.mark.parametrize("env,enabled", [("production", True), ("test", False)])
async def test_sandbox_fails_before_provisioning(monkeypatch, env, enabled):
    monkeypatch.setattr(settings, "app_env", env)
    monkeypatch.setattr(settings, "enable_dev_identities", enabled)
    with pytest.raises(HTTPException) as error:
        await SSOService.sandbox_login(None, None)
    assert error.value.status_code == 403


def test_immutable_storage_rejects_missing_or_corrupt_content(tmp_path):
    from uuid import uuid4
    from app.services.upload_storage import LocalUploads

    doc = uuid4()
    store = LocalUploads(tmp_path)
    first = store.put(doc, b"old")
    second = store.put(doc, b"new")
    assert store.load(doc, first) == b"old"
    assert store.load(doc, second) == b"new"
    with pytest.raises(FileNotFoundError):
        store.load(uuid4(), first)
    store._path(doc, first).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        store.load(doc, first)
    with pytest.raises(ValueError):
        store.put(doc, b"old")
