"""Chaotic FastAPI + asyncio + multi-threaded target workload simulator.

This service intentionally contains production anti-patterns (without any profiler
instrumentation) so TachyonPulse can attach externally via Python 3.15's Tachyon
sampling profiler and isolate them with zero target code changes:
  1. Rogue synchronous `json.loads()` inside deeply nested coroutines.
  2. Hidden 50ms+ blocking `time.sleep()` inside an `async def` route.
  3. Multi-threaded background worker + CPU spikes.
  4. Deliberate memory leak simulation.
  5. Configurable health-check stall to trigger Hung-Process Snapshots.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
import uvicorn


# Deliberate memory leak store (bounded only on explicit reset)
_LEAKED_CHUNKS: list[bytes] = []

# Large JSON payload generated once so rogue json.loads() blocks the loop noticeably
_LARGE_PAYLOAD_DICT = {
    "service": "checkout-gateway",
    "items": [
        {
            "sku": f"SKU-{i:05d}",
            "price_cents": (i * 137) % 10000,
            "tags": ["async", "fastapi", "telemetry", f"shard-{i % 8}"],
            "metadata": {"region": "ap-south-1", "tier": i % 4},
        }
        for i in range(4500)
    ],
}
_LARGE_JSON_BLOB = json.dumps(_LARGE_PAYLOAD_DICT)

# Shared background worker state
_WORKER_STOP = threading.Event()
_WORKER_STATS: dict[str, Any] = {
    "iterations": 0,
    "last_digest": "",
    "active_profile": os.getenv("TARGET_PROFILE", "baseline"),
}


def _background_digest_step(rounds: int = 800) -> str:
    """CPU work executed on a dedicated background OS thread."""
    payload = b"tachyon-pulse-worker-frame"
    digest = payload
    for _ in range(rounds):
        digest = hashlib.sha256(digest).digest()
    return digest.hex()[:16]


def _background_worker_loop() -> None:
    """Continuous background thread to exercise multi-threaded stack walking."""
    while not _WORKER_STOP.is_set():
        rounds = 2400 if _WORKER_STATS["active_profile"] == "regressed" else 600
        digest = _background_digest_step(rounds=rounds)
        _WORKER_STATS["iterations"] += 1
        _WORKER_STATS["last_digest"] = digest
        time.sleep(0.02)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _WORKER_STOP.clear()
    worker = threading.Thread(
        target=_background_worker_loop,
        name="BackgroundMetricsWorker",
        daemon=True,
    )
    worker.start()
    try:
        yield
    finally:
        _WORKER_STOP.set()
        worker.join(timeout=2.0)


app = FastAPI(
    title="TachyonPulse Target Workload Simulator",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "pid": os.getpid(),
        "profile": _WORKER_STATS["active_profile"],
        "worker_iterations": _WORKER_STATS["iterations"],
        "leaked_mb": round(sum(len(c) for c in _LEAKED_CHUNKS) / (1024 * 1024), 2),
    }


@app.get("/api/fast")
async def fast_endpoint(work_us: int = Query(default=0, ge=0, le=50000)) -> dict[str, Any]:
    """Lightweight async endpoint used for throughput & overhead auditing."""
    if work_us > 0:
        target = time.perf_counter() + (work_us / 1_000_000)
        while time.perf_counter() < target:
            pass
    await asyncio.sleep(0)
    return {"ok": True, "profile": _WORKER_STATS["active_profile"]}


async def _parse_huge_manifest_blocking() -> int:
    # Rogue synchronous json.loads() on a multi-MB payload inside an async coroutine!
    parsed = json.loads(_LARGE_JSON_BLOB)
    return len(parsed["items"])


async def _validate_payload_async() -> int:
    await asyncio.sleep(0.002)
    return await _parse_huge_manifest_blocking()


async def _handle_order_pipeline() -> dict[str, Any]:
    count = await _validate_payload_async()
    return {"parsed_items": count, "source": "rogue_json_loads"}


@app.get("/api/rogue-json")
async def rogue_json_endpoint() -> dict[str, Any]:
    """Simulates the SRE Use Case: synchronous json.loads() in a deep coroutine."""
    return await _handle_order_pipeline()


def _legacy_sync_cache_lookup(key: str) -> str:
    # Hidden blocking time.sleep() masquerading inside helper called by async def!
    time.sleep(0.055)
    return f"cached:{key}"


async def _fetch_session_metadata(session_id: str) -> str:
    await asyncio.sleep(0.001)
    return _legacy_sync_cache_lookup(session_id)


@app.get("/api/hidden-sleep")
async def hidden_sleep_endpoint(session_id: str = "sess-991") -> dict[str, Any]:
    """Mid-project check route: hidden >50ms blocking time.sleep() inside async def."""
    value = await _fetch_session_metadata(session_id)
    return {"session": value}


def _compute_cpu_heavy_sum(n: int) -> int:
    total = 0
    for i in range(n):
        total += (i * i) % 9973
    return total


@app.get("/api/cpu-spike")
async def cpu_spike_endpoint(iterations: int = Query(default=250_000, ge=1000, le=5_000_000)) -> dict[str, Any]:
    """Deliberate CPU spike blocking the main thread."""
    result = _compute_cpu_heavy_sum(iterations)
    return {"result": result, "iterations": iterations}


@app.post("/api/leak")
async def trigger_memory_leak(mb: int = Query(default=2, ge=1, le=64)) -> dict[str, Any]:
    """Deliberately retain memory buffers to simulate a production memory leak."""
    _LEAKED_CHUNKS.append(b"X" * (mb * 1024 * 1024))
    total_mb = round(sum(len(c) for c in _LEAKED_CHUNKS) / (1024 * 1024), 2)
    return {"allocated_mb": mb, "total_leaked_mb": total_mb}


@app.post("/api/leak/reset")
async def reset_memory_leak() -> dict[str, Any]:
    _LEAKED_CHUNKS.clear()
    return {"total_leaked_mb": 0.0}


@app.post("/api/hang")
async def simulate_hang(seconds: float = Query(default=3.0, ge=0.2, le=15.0)) -> JSONResponse:
    """Blocks the event loop synchronously so /health times out and triggers a dump."""
    time.sleep(seconds)
    return JSONResponse({"recovered_after_sec": seconds})


@app.post("/api/profile/{mode}")
async def set_profile_mode(mode: str) -> dict[str, Any]:
    if mode not in {"baseline", "regressed"}:
        return {"error": "mode must be 'baseline' or 'regressed'"}
    _WORKER_STATS["active_profile"] = mode
    return {"active_profile": mode}


@app.get("/api/work")
async def simulated_work(profile: str | None = None) -> dict[str, Any]:
    """Mixed endpoint supporting baseline (Commit A) vs regressed (Commit B) modes."""
    active = profile or _WORKER_STATS["active_profile"]
    if active == "regressed":
        # Regressed path: adds heavy CPU math + rogue JSON parse
        cpu_val = _compute_cpu_heavy_sum(180_000)
        parsed = await _handle_order_pipeline()
        return {"profile": "regressed", "cpu_val": cpu_val, **parsed}

    # Baseline path: fast async work
    cpu_val = _compute_cpu_heavy_sum(15_000)
    await asyncio.sleep(0.005)
    return {"profile": "baseline", "cpu_val": cpu_val}


def main() -> None:
    host = os.getenv("TARGET_HOST", "127.0.0.1")
    port = int(os.getenv("TARGET_PORT", "8001"))
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
