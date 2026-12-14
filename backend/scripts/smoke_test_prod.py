"""
Post-deploy smoke test script (positive + negative security checks).
Usage:
    python scripts/smoke_test_prod.py https://api.yourdomain.com
"""
import sys
import httpx

DEV_ENVS = {"development", "local", "test"}


def run_smoke_tests(base_url: str) -> None:
    base = base_url.rstrip("/")
    with httpx.Client(timeout=10.0) as client:
        # 1. Liveness & non-dev environment check
        r_health = client.get(f"{base}/health")
        assert r_health.status_code == 200, f"/health returned {r_health.status_code}"
        health = r_health.json()
        assert health.get("app_env", "").lower() not in DEV_ENVS, (
            f"Unsafe app_env in deployment: {health.get('app_env')}"
        )
        assert r_health.headers.get("x-request-id"), "Missing X-Request-ID header"

        # 2. Readiness & DB connectivity
        r_ready = client.get(f"{base}/ready")
        assert r_ready.status_code == 200, f"/ready returned {r_ready.status_code}"
        assert r_ready.json().get("database") is True

        # 3. Negative check: persona-login disabled
        r_persona = client.post(f"{base}/v1/auth/persona-login", json={"role": "admin"})
        assert r_persona.status_code == 403, f"persona-login returned {r_persona.status_code}, expected 403"

        # 4. Negative check: sso/sandbox-login disabled
        r_sso = client.post(
            f"{base}/v1/auth/sso/sandbox-login",
            json={"provider": "google", "corporate_email": "demo@example.com"},
        )
        assert r_sso.status_code == 403, f"sso/sandbox-login returned {r_sso.status_code}, expected 403"

        # 5. Negative check: unauthenticated MCP JSON-RPC rejected (-32001)
        r_rpc = client.post(
            f"{base}/v1/mcp",
            json={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
        )
        assert r_rpc.status_code == 200 and r_rpc.json().get("error", {}).get("code") == -32001

        # 6. Negative check: unauthenticated telemetry rejected (401)
        r_tel = client.get(f"{base}/v1/mcp/telemetry")
        assert r_tel.status_code == 401, f"/v1/mcp/telemetry returned {r_tel.status_code}, expected 401"

    print(f"All production smoke checks PASSED against {base}")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    run_smoke_tests(target)
