"""Centralized outbound network security policy (SSRF, DNS rebinding, redirect, TLS, size bounds)."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import settings

SENSITIVE_HEADER_NAMES = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "x-api-key",
    "x-auth-token",
})

ALLOWED_HTTP_SCHEMES = frozenset({"http", "https"})
BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
})
METADATA_IPS = frozenset({
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("fd00:ec2::254"),
})
UNSAFE_HTTP_PORTS = frozenset({
    22, 23, 25, 53, 110, 111, 135, 137, 138, 139, 143, 389, 445,
    2375, 2376, 3306, 5432, 5433, 6379, 6380, 9200, 11211, 27017, 27018, 27019,
})


class OutboundNetworkError(ValueError):
    """Raised when an outbound connector request violates network security policy."""


def _allowed_private_hosts() -> set[str]:
    raw = (getattr(settings, "connector_allow_private_hosts", None) or "").strip()
    if not raw:
        return set()
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _is_host_explicitly_allowed(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    allowed = _allowed_private_hosts()
    if not allowed or not host:
        return False
    if host in allowed:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    for entry in allowed:
        try:
            if "/" in entry and ip in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


_NAT64_WELL_KNOWN_NETWORK = ipaddress.IPv6Network("64:ff9b::/96")


def _unwrap_embedded_ipv4(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | None:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip in _NAT64_WELL_KNOWN_NETWORK:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def _is_restricted_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    embedded_v4 = _unwrap_embedded_ipv4(ip)
    if embedded_v4 is not None:
        return _is_restricted_ip(embedded_v4)
    if ip in METADATA_IPS:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _resolve_host_ips(hostname: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        ip = ipaddress.ip_address(hostname)
        return [ip]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise OutboundNetworkError(f"Unable to resolve destination host '{hostname}'.") from exc
    resolved: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    seen: set[str] = set()
    for info in infos:
        addr = info[4][0]
        if addr in seen:
            continue
        seen.add(addr)
        try:
            resolved.append(ipaddress.ip_address(addr))
        except ValueError:
            continue
    if not resolved:
        raise OutboundNetworkError(f"Destination host '{hostname}' did not resolve to a valid IP address.")
    return resolved


def validate_ip_addresses(
    hostname: str,
    ips: Iterable[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> None:
    allow_private = _is_host_explicitly_allowed(hostname)
    for ip in ips:
        embedded_v4 = _unwrap_embedded_ipv4(ip)
        if ip in METADATA_IPS or (embedded_v4 is not None and embedded_v4 in METADATA_IPS):
            raise OutboundNetworkError("Access to cloud metadata endpoints is prohibited.")
        if _is_restricted_ip(ip) and not allow_private:
            raise OutboundNetworkError(
                f"Destination host '{hostname}' resolves to a restricted IP range ({ip})."
            )


def validate_outbound_url(
    url: str,
    *,
    resolve_dns: bool = True,
    allowed_ports: frozenset[int] | None = None,
    allow_userinfo: bool = False,
) -> str:
    """Validate an HTTP(S) connector URL against SSRF, metadata, private IP, and unsafe port rules."""
    if not url or not isinstance(url, str):
        raise OutboundNetworkError("URL cannot be empty.")
    clean_url = url.strip()
    parsed = urlparse(clean_url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_HTTP_SCHEMES:
        raise OutboundNetworkError(f"Invalid URL scheme '{scheme}'. Only 'http' and 'https' are permitted.")
    if not parsed.netloc or not parsed.hostname:
        raise OutboundNetworkError("Invalid URL: missing host authority.")
    if not allow_userinfo and (parsed.username or parsed.password):
        raise OutboundNetworkError("Embedded credentials in URLs are not permitted.")
    hostname = parsed.hostname.strip().lower().rstrip(".")
    if hostname in BLOCKED_HOSTNAMES and not _is_host_explicitly_allowed(hostname):
        raise OutboundNetworkError("Internal, loopback, or cloud metadata addresses are not permitted.")
    default_port = 443 if scheme == "https" else 80
    try:
        port = parsed.port if parsed.port is not None else default_port
    except ValueError as exc:
        raise OutboundNetworkError("Invalid destination port.") from exc
    if port < 1 or port > 65535:
        raise OutboundNetworkError("Destination port must be between 1 and 65535.")
    if allowed_ports is not None and port not in allowed_ports:
        raise OutboundNetworkError(f"Destination port {port} is not permitted.")
    if port in UNSAFE_HTTP_PORTS and not _is_host_explicitly_allowed(hostname):
        raise OutboundNetworkError(f"HTTP requests to sensitive service port {port} are prohibited.")

    # Reject literal restricted IPs even when DNS resolution is skipped.
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        validate_ip_addresses(hostname, [literal_ip])
    elif resolve_dns:
        ips = _resolve_host_ips(hostname, port)
        validate_ip_addresses(hostname, ips)
    return clean_url


def validate_db_target(host: str, port: int, *, resolve_dns: bool = True) -> None:
    """Validate database/TCP connector host and port against metadata and unapproved private ranges."""
    clean_host = (host or "").strip().lower().rstrip(".")
    if not clean_host:
        raise OutboundNetworkError("Database host cannot be empty.")
    if port < 1 or port > 65535:
        raise OutboundNetworkError("Port must be between 1 and 65535.")
    if clean_host in BLOCKED_HOSTNAMES and not _is_host_explicitly_allowed(clean_host):
        raise OutboundNetworkError("Internal, loopback, or cloud metadata database hosts are not permitted.")
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal_ip = ipaddress.ip_address(clean_host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        validate_ip_addresses(clean_host, [literal_ip])
    elif resolve_dns:
        ips = _resolve_host_ips(clean_host, port)
        validate_ip_addresses(clean_host, ips)


def _url_origin(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    default_port = 443 if scheme == "https" else (80 if scheme == "http" else 0)
    port = parsed.port if parsed.port is not None else default_port
    return (scheme, host, port)


def _headers_contain_credentials(
    headers: dict[str, str] | None,
    auth: tuple[str, str] | None = None,
) -> bool:
    if auth is not None:
        return True
    if not headers:
        return False
    return any(k.lower() in SENSITIVE_HEADER_NAMES and bool(v) for k, v in headers.items())


def derive_credential_binding(source_type: str, config: dict | None) -> dict[str, str | int]:
    """Derive canonical provider/destination identity that stored credentials are bound to."""
    cfg = config or {}
    stype = (source_type or "").lower().strip()
    if stype in ("github", "repo", "git"):
        repo = str(cfg.get("repo") or cfg.get("repository") or "").strip().lower().rstrip("/")
        owner = str(cfg.get("owner") or cfg.get("organization") or (repo.split("/")[0] if "/" in repo else "")).strip().lower()
        return {"provider": "github", "scheme": "https", "host": "api.github.com", "port": 443, "origin": "https://api.github.com", "account": owner}
    if stype in ("slack", "slack_channel", "slack_workspace"):
        return {"provider": "slack", "scheme": "https", "host": "slack.com", "port": 443, "origin": "https://slack.com", "account": ""}
    if stype in ("jira", "jira_issues", "confluence", "wiki"):
        raw_url = str(cfg.get("base_url") or cfg.get("url") or cfg.get("jiraBaseUrl") or cfg.get("confluenceBaseUrl") or "").strip()
        if raw_url:
            scheme, host, port = _url_origin(raw_url)
            origin = f"{scheme}://{host}:{port}" if port not in (80, 443, 0) else f"{scheme}://{host}"
        else:
            scheme, host, port, origin = "", "", 0, ""
        acct = str(cfg.get("user_email") or cfg.get("email") or "").strip().lower()
        prov = "jira" if stype.startswith("jira") else "confluence"
        return {"provider": prov, "scheme": scheme, "host": host, "port": port, "origin": origin, "account": acct}
    if stype in ("postgresql", "postgres"):
        host = str(cfg.get("host") or "").strip().lower().rstrip(".")
        port = int(cfg.get("port") or 5432)
        db = str(cfg.get("database") or "").strip()
        user = str(cfg.get("username") or "").strip()
        return {"provider": "postgresql", "scheme": "postgresql", "host": host, "port": port, "origin": f"postgresql://{host}:{port}/{db}", "account": user}
    if stype in ("mongodb", "mongodb_atlas", "mongo", "mongodb_self"):
        raw_uri = str(cfg.get("connection_string") or cfg.get("uri") or cfg.get("mongo_uri") or cfg.get("mongoUri") or "").strip()
        parsed = urlparse(raw_uri) if raw_uri else None
        scheme = (parsed.scheme or "mongodb").lower() if parsed else "mongodb"
        host = (parsed.hostname or "").strip().lower().rstrip(".") if parsed else ""
        port = int(parsed.port or (27017 if scheme == "mongodb" else 0)) if parsed else 27017
        user = (parsed.username or "").strip() if parsed else ""
        db = str(cfg.get("database") or "").strip()
        return {"provider": "mongodb", "scheme": scheme, "host": host, "port": port, "origin": f"{scheme}://{host}:{port}/{db}", "account": user}
    raw_ep = str(cfg.get("endpoint") or cfg.get("instance_url") or cfg.get("base_url") or cfg.get("host") or "").strip()
    if raw_ep.startswith(("http://", "https://")):
        scheme, host, port = _url_origin(raw_ep)
        origin = f"{scheme}://{host}:{port}" if port not in (80, 443, 0) else f"{scheme}://{host}"
    else:
        host = raw_ep.split("://")[-1].split("/")[0].split(":")[0].strip().lower()
        port = int(cfg.get("port") or 0)
        scheme, origin = "tcp", f"tcp://{host}:{port}" if host else ""
    acct = str(cfg.get("username") or cfg.get("user_email") or cfg.get("email") or "").strip().lower()
    return {"provider": stype, "scheme": scheme, "host": host, "port": port, "origin": origin, "account": acct}


def credential_bindings_match(existing: dict | None, new: dict | None) -> bool:
    """Return True only if existing and candidate destination bindings match exactly."""
    if not existing or not new:
        return False
    for key in ("provider", "scheme", "host", "port", "origin", "account"):
        if str(existing.get(key) or "").strip().lower() != str(new.get(key) or "").strip().lower():
            return False
    return True


def resolve_and_pin_db_target(host: str, port: int) -> tuple[str, str, int]:
    """
    Validate a database/TCP host & port and resolve DNS once so callers can dial
    the exact checked IP address (eliminating DNS-rebinding TOCTOU).
    Returns (clean_host, pinned_ip, port).
    """
    clean_host = (host or "").strip().lower().rstrip(".")
    if not clean_host:
        raise OutboundNetworkError("Database host cannot be empty.")
    if port < 1 or port > 65535:
        raise OutboundNetworkError("Port must be between 1 and 65535.")
    if clean_host in BLOCKED_HOSTNAMES and not _is_host_explicitly_allowed(clean_host):
        raise OutboundNetworkError("Internal, loopback, or cloud metadata database hosts are not permitted.")
    try:
        literal_ip = ipaddress.ip_address(clean_host)
        validate_ip_addresses(clean_host, [literal_ip])
        return clean_host, str(literal_ip), port
    except ValueError:
        pass
    ips = _resolve_host_ips(clean_host, port)
    validate_ip_addresses(clean_host, ips)
    return clean_host, str(ips[0]), port


class _BoundedAsyncByteStream(httpx.AsyncByteStream):
    """Wrap an httpx AsyncByteStream and abort immediately when bytes exceed max_bytes."""

    def __init__(self, inner: httpx.AsyncByteStream, max_bytes: int) -> None:
        self._inner = inner
        self._max_bytes = max_bytes
        self._seen = 0

    async def __aiter__(self):
        try:
            async for chunk in self._inner:
                self._seen += len(chunk)
                if self._seen > self._max_bytes:
                    raise OutboundNetworkError(
                        f"Outbound response exceeded maximum allowed size ({self._max_bytes} bytes)."
                    )
                yield chunk
        except OutboundNetworkError:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        await self._inner.aclose()


def _check_content_length_limit(headers: httpx.Headers, limit_bytes: int) -> None:
    raw_cl = headers.get("content-length")
    if not raw_cl:
        return
    try:
        declared = int(str(raw_cl).strip())
    except ValueError:
        return
    if declared > limit_bytes:
        raise OutboundNetworkError(
            f"Outbound response Content-Length ({declared} bytes) exceeded maximum allowed size ({limit_bytes} bytes)."
        )


def _default_max_response_bytes(max_bytes: int | None = None) -> int:
    if max_bytes is not None:
        return max(1, int(max_bytes))
    return max(1, int(getattr(settings, "connector_max_response_bytes", 10 * 1024 * 1024)))


class PinnedAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """
    httpx AsyncHTTPTransport that validates every outbound URL, resolves DNS once,
    pins the TCP dial to the checked literal IP, preserves the Host header,
    preserves TLS SNI/hostname verification for DNS HTTPS targets, and enforces
    bounded streaming response sizes.
    """

    def __init__(self, max_bytes: int | None = None, **kwargs: Any) -> None:
        kwargs["verify"] = True
        kwargs["trust_env"] = False
        self._max_bytes = _default_max_response_bytes(max_bytes)
        super().__init__(**kwargs)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        clean_url, pinned_ip, hostname, port = resolve_and_pin_outbound_url(
            str(request.url), resolve_dns=True
        )
        dial_url, dial_headers, dial_ext = _build_pinned_request_target(
            clean_url, pinned_ip, hostname, port, dict(request.headers)
        )
        merged_ext = {**dict(request.extensions), **dial_ext}
        pinned_request = httpx.Request(
            method=request.method,
            url=dial_url,
            headers=dial_headers,
            stream=request.stream,
            extensions=merged_ext,
        )
        response = await super().handle_async_request(pinned_request)
        try:
            _check_content_length_limit(response.headers, self._max_bytes)
        except OutboundNetworkError:
            await response.aclose()
            raise
        if isinstance(response.stream, httpx.AsyncByteStream):
            return httpx.Response(
                status_code=response.status_code,
                headers=response.headers,
                stream=_BoundedAsyncByteStream(response.stream, self._max_bytes),
                extensions=response.extensions,
                request=pinned_request,
            )
        return response


def create_pinned_http_client(
    *,
    timeout: float | httpx.Timeout = 15.0,
    follow_redirects: bool = False,
    verify: bool = True,
    trust_env: bool = False,
    max_bytes: int | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """
    Construct a connector httpx.AsyncClient with fail-closed security defaults:
    trust_env=False, follow_redirects=False, verify=True, DNS-pinning transport,
    and bounded streaming response sizes.
    """
    if trust_env:
        raise OutboundNetworkError("Connector HTTP clients must set trust_env=False.")
    if follow_redirects:
        raise OutboundNetworkError("Connector HTTP clients must set follow_redirects=False.")
    if verify is not True:
        raise OutboundNetworkError("Connector HTTP clients must enforce TLS certificate verification.")
    if "transport" not in kwargs:
        kwargs["transport"] = PinnedAsyncHTTPTransport(max_bytes=max_bytes)
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        verify=True,
        trust_env=False,
        **kwargs,
    )


def resolve_and_pin_outbound_url(
    url: str,
    *,
    resolve_dns: bool = True,
    allowed_ports: frozenset[int] | None = None,
    allow_userinfo: bool = False,
) -> tuple[str, str | None, str, int]:
    """
    Validate an HTTP(S) URL and resolve DNS once so callers can pin the TCP dial
    to the exact checked IP address (eliminating DNS-rebinding TOCTOU).
    Returns (clean_url, pinned_ip_or_none, hostname, port).
    """
    clean_url = validate_outbound_url(
        url,
        resolve_dns=False,
        allowed_ports=allowed_ports,
        allow_userinfo=allow_userinfo,
    )
    scheme, hostname, port = _url_origin(clean_url)
    try:
        literal_ip = ipaddress.ip_address(hostname)
        validate_ip_addresses(hostname, [literal_ip])
        return clean_url, str(literal_ip), hostname, port
    except ValueError:
        pass
    if not resolve_dns:
        return clean_url, None, hostname, port
    ips = _resolve_host_ips(hostname, port)
    validate_ip_addresses(hostname, ips)
    return clean_url, str(ips[0]), hostname, port


def _build_pinned_request_target(url: str, pinned_ip: str | None, hostname: str, port: int, base_headers: dict[str, str] | None) -> tuple[str, dict[str, str] | None, dict[str, Any]]:
    """Rewrite URL authority to pinned IP while preserving Host header and TLS SNI/hostname verification."""
    if not pinned_ip:
        return url, dict(base_headers) if base_headers else None, {}
    parsed = httpx.URL(url)
    # Preserve literal IPv6 bracket formatting via httpx.URL(host=...).
    pinned_url = str(parsed.copy_with(host=pinned_ip))
    headers = {k: v for k, v in (base_headers or {}).items() if k.lower() != "host"}
    default_port = 443 if parsed.scheme == "https" else 80
    is_ip = False
    try:
        ipaddress.ip_address(hostname)
        is_ip = True
    except ValueError:
        pass
    fmt_host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    host_header = fmt_host if port == default_port else f"{fmt_host}:{port}"
    headers["Host"] = host_header
    extensions: dict[str, Any] = {}
    if parsed.scheme == "https" and not is_ip:
        extensions["sni_hostname"] = hostname
    return pinned_url, headers, extensions


async def safe_http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    auth: tuple[str, str] | None = None,
    timeout: float = 10.0,
    max_redirects: int = 3,
    max_bytes: int | None = None,
    resolve_dns: bool = True,
    allow_cross_origin_redirect: bool = False,
) -> tuple[int, dict[str, str], bytes]:
    """Perform a TLS-verified, SSRF-guarded, DNS-pinned, credential-bound, redirect-validated, size-bounded HTTP request."""
    limit_bytes = max_bytes if max_bytes is not None else int(
        getattr(settings, "connector_max_response_bytes", 10 * 1024 * 1024)
    )
    current_url, pinned_ip, cur_host, cur_port = resolve_and_pin_outbound_url(url, resolve_dns=resolve_dns)
    initial_origin = _url_origin(current_url)
    has_creds = _headers_contain_credentials(headers, auth)
    current_headers = dict(headers) if headers else None
    current_auth = auth
    current_method = method.upper()
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        follow_redirects=False,
        verify=True,
        trust_env=False,
    ) as client:
        for _ in range(max_redirects + 1):
            dial_url, dial_headers, dial_ext = _build_pinned_request_target(
                current_url, pinned_ip, cur_host, cur_port, current_headers
            )
            async with client.stream(
                current_method,
                dial_url,
                headers=dial_headers,
                params=params,
                auth=current_auth,
                extensions=dial_ext or None,
            ) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise OutboundNetworkError("Redirect response missing Location header.")
                    next_raw = urljoin(current_url, location)
                    next_url, next_ip, next_host, next_port = resolve_and_pin_outbound_url(
                        next_raw, resolve_dns=resolve_dns
                    )
                    next_origin = _url_origin(next_url)
                    if next_origin != initial_origin:
                        # Reject scheme downgrades and any credentialed cross-origin redirect.
                        if initial_origin[0] == "https" and next_origin[0] != "https":
                            raise OutboundNetworkError("Redirect downgraded HTTPS connection to insecure scheme.")
                        if has_creds and not allow_cross_origin_redirect:
                            raise OutboundNetworkError(
                                "Cross-origin redirect blocked for authenticated request to prevent credential disclosure."
                            )
                        # Always strip sensitive headers/auth on cross-origin hops.
                        current_auth = None
                        if current_headers:
                            current_headers = {
                                k: v for k, v in current_headers.items() if k.lower() not in SENSITIVE_HEADER_NAMES
                            }
                    current_url, pinned_ip, cur_host, cur_port = next_url, next_ip, next_host, next_port
                    params = None
                    if resp.status_code == 303 and current_method != "HEAD":
                        current_method = "GET"
                    continue
                _check_content_length_limit(resp.headers, limit_bytes)
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > limit_bytes:
                        raise OutboundNetworkError(f"Outbound response exceeded maximum allowed size ({limit_bytes} bytes).")
                    chunks.append(chunk)
                return resp.status_code, dict(resp.headers), b"".join(chunks)
    raise OutboundNetworkError("Too many redirects.")
