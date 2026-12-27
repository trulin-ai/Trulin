"""Memory and concurrency characterization for SelectiveGZipMiddleware (PB1-R05).

Distinguishes:
- app_payload_bytes      : pre-built app-owned response payload bytes
- staging_cap_bytes      : configured DEFAULT_MAX_BUFFER_BYTES (256 KiB staging limit)
- traced_peak_delta_bytes: peak tracemalloc delta ABOVE preallocated app inputs
                           (includes staging chunks + b''.join() copy + gzip output!)
- rss_delta_kb           : process RSS delta across the concurrent burst
"""

from __future__ import annotations

import asyncio
import json
import os
import resource
import sys
import tracemalloc
from pathlib import Path

# Support running inside container (/app) or local repo (backend/)
_cands = [Path("/app")]
if len(Path(__file__).resolve().parents) > 3:
    _cands.append(Path(__file__).resolve().parents[3] / "backend")
for cand in _cands:
    if (cand / "app" / "core" / "perf_middleware.py").exists():
        sys.path.insert(0, str(cand))
        break

from app.core.perf_middleware import DEFAULT_MAX_BUFFER_BYTES, SelectiveGZipMiddleware  # noqa: E402


def _make_payload(kind: str) -> tuple[bytes, int]:
    """Return (payload_bytes, chunk_size)."""
    if kind == "small_200b":
        return b'{"ok":true,"data":"' + b"a" * 170 + b'"}', 200
    if kind == "near_cap_240k_compressible":
        return b'{"items":["' + (b"policy-rule-alpha-" * 13650) + b'"]}', 16 * 1024
    if kind == "near_cap_240k_random":
        rng = os.urandom(180_000).hex().encode("ascii")  # ~360k hex -> slice to ~240k
        # Actually use base64-like varied high-entropy ASCII bytes
        import base64
        data = base64.b64encode(os.urandom(179_000))  # ~238.7 KiB
        return b'{"blob":"' + data + b'"}', 16 * 1024
    if kind == "over_cap_1m_chunked":
        return b'{"items":["' + (b"x" * 64) * 16380 + b'"]}', 32 * 1024
    if kind == "single_chunk_1m":
        body = b'{"items":["' + (b"y" * 64) * 16380 + b'"]}'
        return body, len(body)
    if kind == "chunked_200k_16k":
        return b'{"items":["' + (b"chunk-" * 34000) + b'"]}', 16 * 1024
    raise ValueError(kind)


async def _run_case(kind: str, concurrency: int, cancel_midway: bool = False) -> dict:
    payload, chunk_size = _make_payload(kind)
    chunks = [payload[i:i + chunk_size] for i in range(0, len(payload), chunk_size)]

    async def app(scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json")],
        })
        for idx, ch in enumerate(chunks):
            await send({"type": "http.response.body", "body": ch, "more_body": idx < len(chunks) - 1})
            if cancel_midway and idx == 1:
                raise asyncio.CancelledError()
            await asyncio.sleep(0)

    mw = SelectiveGZipMiddleware(app, minimum_size=1024, compresslevel=5, max_buffer_bytes=DEFAULT_MAX_BUFFER_BYTES)

    async def one():
        rx_bytes = 0
        enc = "none"
        async def send(msg):
            nonlocal rx_bytes, enc
            if msg["type"] == "http.response.start":
                for k, v in msg.get("headers", []):
                    if k.lower() == b"content-encoding":
                        enc = v.decode("latin-1")
            elif msg["type"] == "http.response.body":
                rx_bytes += len(msg.get("body", b""))

        try:
            await mw(
                {"type": "http", "method": "GET", "path": "/v1/claims", "query_string": b"", "headers": [(b"accept-encoding", b"gzip")]},
                lambda: None,
                send,
            )
            return rx_bytes, enc, False
        except asyncio.CancelledError:
            return rx_bytes, enc, True

    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    tracemalloc.start()
    try:
        outcomes = await asyncio.gather(*(one() for _ in range(concurrency)))
        current_mem, peak_mem = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    rss_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    return {
        "kind": kind,
        "concurrency": concurrency,
        "cancel_midway": cancel_midway,
        "app_payload_bytes": len(payload),
        "staging_cap_bytes": DEFAULT_MAX_BUFFER_BYTES,
        "traced_peak_delta_bytes": int(peak_mem),
        "traced_peak_per_req_bytes": int(peak_mem // concurrency),
        "traced_retained_after_bytes": int(current_mem),
        "rss_before_kb": int(rss_before),
        "rss_after_kb": int(rss_after),
        "rss_delta_kb": int(rss_after - rss_before),
        "encoding": outcomes[0][1],
        "wire_bytes_per_req": int(outcomes[0][0]),
        "cancelled_count": sum(1 for _, _, c in outcomes if c),
    }


async def main() -> None:
    rows = []
    for kind in (
        "small_200b",
        "near_cap_240k_compressible",
        "near_cap_240k_random",
        "chunked_200k_16k",
        "over_cap_1m_chunked",
        "single_chunk_1m",
    ):
        for conc in (1, 5, 10, 20):
            rows.append(await _run_case(kind, conc, cancel_midway=False))
    for conc in (1, 5, 10, 20):
        rows.append(await _run_case("near_cap_240k_compressible", conc, cancel_midway=True))

    result = {
        "staging_cap_bytes": DEFAULT_MAX_BUFFER_BYTES,
        "note": "DEFAULT_MAX_BUFFER_BYTES caps body_chunks staging only; traced_peak_delta_bytes includes staging + b''.join() copy + gzip.compress() output + concurrent overlap.",
        "rows": rows,
    }
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(result, indent=2), encoding="utf-8")
    else:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
