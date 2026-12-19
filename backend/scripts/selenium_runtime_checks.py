"""Fail-closed host endpoint checks for the isolated Selenium test database."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import socket
import sys
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url


_LOOPBACK_MAPPING = re.compile(r"^127\.0\.0\.1:(?P<port>[0-9]{1,5})$")
_SAFE_HOST = re.compile(r"^[0-9a-fA-F:.]+$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_SAFE_PORT_TARGET = re.compile(r"^[0-9]{1,5}/(?:tcp|udp|sctp)$")


def _safe_port(value: Any) -> str:
    text_value = str(value)
    return text_value if text_value.isdigit() and 1 <= int(text_value) <= 65535 else "[invalid]"


def _safe_host(value: Any) -> str:
    text_value = str(value)
    return text_value if _SAFE_HOST.fullmatch(text_value) else "[invalid]"


def _port_number(value: Any) -> int:
    """Compose emits published ports as strings and target ports as integers."""
    if isinstance(value, bool):
        raise ValueError("port must be an integer")
    number = int(value)
    if not 1 <= number <= 65535:
        raise ValueError("port is outside the valid TCP port range")
    return number


def _config_mapping_diagnostic(config: dict[str, Any]) -> str:
    if not isinstance(config, dict):
        raise ValueError("Effective Compose configuration must be an object.")
    services = config.get("services") or {}
    if not isinstance(services, dict):
        return "[invalid]"
    mappings: list[str] = []
    for service_name, service in services.items():
        safe_service = service_name if isinstance(service_name, str) and _SAFE_NAME.fullmatch(service_name) else "[invalid]"
        if not isinstance(service, dict):
            mappings.append(f"{safe_service}=[invalid]")
            continue
        for port in service.get("ports") or []:
            if not isinstance(port, dict):
                mappings.append(f"{safe_service}=[invalid]")
                continue
            host = _safe_host(port.get("host_ip", "0.0.0.0"))
            host_port = _safe_port(port.get("published", ""))
            target = _safe_port(port.get("target", ""))
            protocol = port.get("protocol", "tcp")
            if protocol not in {"tcp", "udp", "sctp"}:
                protocol = "[invalid]"
            mappings.append(f"{safe_service}={host}:{host_port}->{target}/{protocol}")
    return ";".join(mappings) if mappings else "[missing]"


def validate_effective_compose_config(config_json: str, expected_port: int) -> str:
    """Validate the merged per-invocation Compose model without exposing its env values."""
    try:
        config = json.loads(config_json)
    except (TypeError, ValueError):
        raise ValueError("Effective Compose configuration is not valid JSON.") from None
    expected = f"127.0.0.1:{expected_port}->5432/tcp"
    actual = _config_mapping_diagnostic(config)
    print(f"EXPECTED_COMPOSE_MAPPING=postgres={expected}", flush=True)
    print(f"ACTUAL_COMPOSE_MAPPINGS={actual}", flush=True)

    services = config.get("services") or {}
    postgres = services.get("postgres") or {}
    networks = config.get("networks") or {}
    network = networks.get("testnet") or {}
    attached_networks = postgres.get("networks") or {}
    postgres_uses_testnet = "testnet" in attached_networks
    if not postgres_uses_testnet:
        raise ValueError("Effective Compose PostgreSQL service is not attached to testnet.")
    if network.get("internal", False) is not False:
        raise ValueError("Selenium invocation network must disable internal-only mode to support the required host-published endpoint.")
    if network.get("external", False):
        raise ValueError("Selenium invocation must use its Compose-owned test network.")

    all_ports = [
        (service_name, port)
        for service_name, service in services.items()
        for port in (service.get("ports") or [])
    ]
    if len(all_ports) != 1 or all_ports[0][0] != "postgres":
        raise ValueError("Effective Compose configuration has missing or conflicting published service ports.")
    port = all_ports[0][1]
    try:
        valid_mapping = (
            port.get("host_ip") == "127.0.0.1"
            and _port_number(port.get("published")) == expected_port
            and _port_number(port.get("target")) == 5432
            and port.get("protocol", "tcp") == "tcp"
        )
    except (TypeError, ValueError):
        valid_mapping = False
    if not valid_mapping:
        raise ValueError("Effective Compose PostgreSQL mapping must be exactly the expected loopback TCP port.")
    return actual


def _runtime_mapping_diagnostic(bindings: dict[str, Any]) -> str:
    mappings: list[str] = []
    for target, entries in bindings.items():
        safe_target = target if isinstance(target, str) and _SAFE_PORT_TARGET.fullmatch(target) else "[invalid]"
        if not isinstance(entries, list) or not entries:
            mappings.append(f"{safe_target}=[unpublished]")
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                mappings.append(f"{safe_target}=[invalid]")
                continue
            host = _safe_host(entry.get("HostIp", ""))
            host_port = _safe_port(entry.get("HostPort", ""))
            mappings.append(f"{host}:{host_port}->{safe_target}")
    return ";".join(mappings) if mappings else "[missing]"


def validate_runtime_port_bindings(bindings_json: str, expected_port: int) -> str:
    """Validate Docker inspect's structured binding map; reject all extra/wildcard binds."""
    try:
        bindings = json.loads(bindings_json)
    except (TypeError, ValueError):
        raise ValueError("Docker inspect port bindings are not valid JSON.") from None
    if not isinstance(bindings, dict):
        raise ValueError("Docker inspect did not return a port-binding object.")
    actual = _runtime_mapping_diagnostic(bindings)
    expected = f"127.0.0.1:{expected_port}->5432/tcp"
    print(f"EXPECTED_DOCKER_BINDING={expected}", flush=True)
    print(f"ACTUAL_DOCKER_BINDINGS={actual}", flush=True)

    if set(bindings) != {"5432/tcp"}:
        raise ValueError("Docker inspect reports missing, unrelated, or conflicting published container ports.")
    entries = bindings.get("5432/tcp")
    if not isinstance(entries, list) or len(entries) != 1:
        raise ValueError("Docker inspect must report exactly one host binding for PostgreSQL TCP/5432.")
    entry = entries[0]
    if not isinstance(entry, dict) or entry.get("HostIp") != "127.0.0.1":
        raise ValueError("Docker inspect PostgreSQL binding must use the exact 127.0.0.1 host address.")
    try:
        actual_port = int(entry.get("HostPort", ""))
    except (TypeError, ValueError):
        raise ValueError("Docker inspect PostgreSQL host port is missing or invalid.") from None
    if actual_port != expected_port:
        raise ValueError("Docker inspect PostgreSQL host port differs from the invocation's expected port.")
    return actual


def validate_published_mapping(mapping: str, expected_port: int) -> tuple[str, int]:
    """Parse Compose port text for diagnostics; runtime authorization uses Docker inspect."""
    lines = [line.strip() for line in mapping.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("Compose did not report exactly one published PostgreSQL endpoint.")
    match = _LOOPBACK_MAPPING.fullmatch(lines[0])
    if not match:
        raise ValueError("PostgreSQL must be published only on 127.0.0.1.")
    actual_port = int(match.group("port"))
    if actual_port != expected_port:
        raise ValueError("Compose published PostgreSQL on a port different from the invocation port.")
    return "127.0.0.1", actual_port


def validate_effective_database_target(
    *,
    database_url: str,
    app_env: str,
    expected_host: str,
    expected_port: int,
    expected_database: str,
    postgres_server: str,
    postgres_port: int,
    postgres_db: str,
    postgres_user: str,
    postgres_password: str,
    environment_user: str,
    environment_password: str,
) -> None:
    """Check effective Pydantic settings and individual env values without exposing secrets."""
    if app_env.strip().lower() != "test":
        raise ValueError("Effective APP_ENV is not test.")
    if postgres_server != expected_host or int(postgres_port) != expected_port:
        raise ValueError("Effective individual PostgreSQL host/port differs from the invocation endpoint.")
    if postgres_db != expected_database:
        raise ValueError("Effective individual PostgreSQL database differs from the invocation database.")
    if postgres_user != environment_user or postgres_password != environment_password:
        raise ValueError("Effective individual PostgreSQL credentials do not match inherited test environment values.")

    try:
        url = make_url(database_url)
    except Exception as exc:
        raise ValueError("Effective DATABASE_URL is invalid.") from None
    if url.drivername != "postgresql+asyncpg":
        raise ValueError("Effective DATABASE_URL must use the application's asyncpg driver.")
    if url.host != expected_host or url.port != expected_port or url.database != expected_database:
        raise ValueError("Effective DATABASE_URL differs from the invocation's loopback database endpoint.")
    if url.username != postgres_user or url.password != postgres_password:
        raise ValueError("Effective DATABASE_URL credentials differ from individual PostgreSQL settings.")


def wait_for_tcp_endpoint(host: str, port: int, timeout_seconds: float = 45.0) -> None:
    """Wait a bounded interval for a TCP listener; never probes non-loopback hosts."""
    if host != "127.0.0.1" or not 1 <= int(port) <= 65535:
        raise ValueError("Database readiness probes are restricted to the selected loopback endpoint.")
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last_error: OSError | None = None
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, int(port)), timeout=min(0.5, max(0.05, deadline - time.monotonic()))):
                return
        except OSError as exc:
            last_error = exc
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    error_name = type(last_error).__name__ if last_error else "TimeoutError"
    raise TimeoutError(f"Loopback PostgreSQL endpoint did not become ready within {timeout_seconds:.1f}s ({error_name}).")


def _load_effective_settings() -> Any:
    from app.core.config import settings

    return settings


async def _assert_current_database(expected_database: str) -> None:
    from app.db.database import engine

    try:
        async with engine.connect() as connection:
            actual_database = await connection.scalar(text("SELECT current_database()"))
    except Exception as exc:
        raise RuntimeError(f"Authenticated PostgreSQL connection failed ({type(exc).__name__}).") from None
    finally:
        await engine.dispose()
    if actual_database != expected_database:
        raise RuntimeError("Authenticated PostgreSQL connection reached an unexpected database identity.")


def verify_database_endpoint(expected_host: str, expected_port: int, expected_database: str) -> None:
    if expected_host != "127.0.0.1":
        raise ValueError("Expected database host must be loopback.")
    if os.getenv("APP_ENV", "").strip().lower() != "test":
        raise ValueError("Inherited APP_ENV is not test.")
    if os.getenv("TRULIN_DISPOSABLE_DB") != expected_database:
        raise ValueError("Inherited disposable database name does not match the invocation.")

    settings = _load_effective_settings()
    inherited_database_url = os.getenv("DATABASE_URL", "")
    if not inherited_database_url:
        raise ValueError("Inherited DATABASE_URL is missing.")
    validate_effective_database_target(
        database_url=settings.database_url or "",
        app_env=settings.app_env,
        expected_host=expected_host,
        expected_port=expected_port,
        expected_database=expected_database,
        postgres_server=settings.postgres_server,
        postgres_port=settings.postgres_port,
        postgres_db=settings.postgres_db,
        postgres_user=settings.postgres_user,
        postgres_password=settings.postgres_password,
        environment_user=os.getenv("POSTGRES_USER", ""),
        environment_password=os.getenv("POSTGRES_PASSWORD", ""),
    )
    validate_effective_database_target(
        database_url=inherited_database_url,
        app_env=os.getenv("APP_ENV", ""),
        expected_host=expected_host,
        expected_port=expected_port,
        expected_database=expected_database,
        postgres_server=os.getenv("POSTGRES_SERVER", ""),
        postgres_port=int(os.getenv("POSTGRES_PORT", "0")),
        postgres_db=os.getenv("POSTGRES_DB", ""),
        postgres_user=os.getenv("POSTGRES_USER", ""),
        postgres_password=os.getenv("POSTGRES_PASSWORD", ""),
        environment_user=os.getenv("POSTGRES_USER", ""),
        environment_password=os.getenv("POSTGRES_PASSWORD", ""),
    )
    print(
        f"DATABASE_SETTINGS_VERIFIED host={expected_host} port={expected_port} "
        f"database={expected_database} APP_ENV=test",
        flush=True,
    )
    wait_for_tcp_endpoint(expected_host, expected_port)
    print(f"CHECKPOINT=DATABASE_ENDPOINT_VERIFIED host={expected_host} port={expected_port}", flush=True)
    asyncio.run(_assert_current_database(expected_database))
    print(f"CHECKPOINT=DATABASE_CONNECTION_VERIFIED database={expected_database}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="action", required=True)
    mapping_parser = subparsers.add_parser("validate-mapping")
    mapping_parser.add_argument("--mapping", required=True)
    mapping_parser.add_argument("--expected-port", required=True, type=int)
    config_parser = subparsers.add_parser("validate-compose-config")
    config_parser.add_argument("--expected-port", required=True, type=int)
    inspect_parser = subparsers.add_parser("validate-inspect-bindings")
    inspect_parser.add_argument("--expected-port", required=True, type=int)
    stdin_parser = subparsers.add_parser("validate-stdin")
    stdin_parser.add_argument("--kind", choices=("compose-config", "inspect-bindings"), required=True)
    stdin_parser.add_argument("--expected-port", required=True, type=int)
    database_parser = subparsers.add_parser("verify-database")
    database_parser.add_argument("--host", required=True)
    database_parser.add_argument("--port", required=True, type=int)
    database_parser.add_argument("--database", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "validate-mapping":
            host, port = validate_published_mapping(args.mapping, args.expected_port)
            print(f"CHECKPOINT=DATABASE_MAPPING_VERIFIED host={host} port={port}")
        elif args.action == "validate-compose-config":
            validate_effective_compose_config(sys.stdin.read(), args.expected_port)
            print("CHECKPOINT=COMPOSE_CONFIG_VERIFIED")
        elif args.action == "validate-inspect-bindings":
            validate_runtime_port_bindings(sys.stdin.read(), args.expected_port)
            print("CHECKPOINT=DOCKER_BINDING_VERIFIED")
        elif args.action == "validate-stdin":
            if args.kind == "compose-config":
                validate_effective_compose_config(sys.stdin.read(), args.expected_port)
                print("CHECKPOINT=COMPOSE_CONFIG_VERIFIED")
            else:
                validate_runtime_port_bindings(sys.stdin.read(), args.expected_port)
                print("CHECKPOINT=DOCKER_BINDING_VERIFIED")
        else:
            verify_database_endpoint(args.host, args.port, args.database)
    except Exception as exc:
        print(f"SELENIUM_INFRA_CHECK_FAILED type={type(exc).__name__} detail={exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
