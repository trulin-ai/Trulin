"""Credential-safety regression checks for Selenium timeout diagnostics."""

from tests.e2e.conftest import _safe_diagnostic_url, _sanitize_diagnostic_text


def test_timeout_diagnostics_redact_bearer_access_token_password_and_email() -> None:
    output = _sanitize_diagnostic_text(
        "Authorization: Bearer sentinel.jwt.value access_token=access-sentinel "
        "password=secret-sentinel user=synthetic@example.invalid"
    )

    for secret in ("sentinel.jwt.value", "access-sentinel", "secret-sentinel", "synthetic@example.invalid"):
        assert secret not in output
    assert "[redacted]" in output
    assert "[email redacted]" in output


def test_timeout_diagnostic_urls_strip_credentials_and_mask_sensitive_query_keys() -> None:
    output = _safe_diagnostic_url(
        "https://synthetic-user:synthetic-password@example.invalid/v1/auth/me?workspace_id=ws_e2e&access_token=access-sentinel"
    )

    assert "synthetic-user" not in output
    assert "synthetic-password" not in output
    assert "access-sentinel" not in output
    assert "workspace_id=ws_e2e" in output
    assert "access_token=%5Bredacted%5D" in output
