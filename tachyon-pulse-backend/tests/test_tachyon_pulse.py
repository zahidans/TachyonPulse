"""End-to-end test suite for TachyonPulse on Python 3.15."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tachyon_pulse.blocker_detector import EventLoopBlockerDetector
from tachyon_pulse.compiler import (
    compile_differential_tree,
    compile_flamegraph_tree,
    compute_function_stats,
    compute_top_regressions,
    export_html_report,
)
from tachyon_pulse.sampler import TachyonSampler, capture_one_shot_dump
from tachyon_pulse.server import app
from tachyon_pulse.watchdog import HungProcessWatchdog


ROOT_DIR = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.asyncio
async def test_sys_monitoring_detects_sync_blocker_without_false_positive() -> None:
    detector = EventLoopBlockerDetector(threshold_ms=20.0)

    async def clean_async_task() -> None:
        await asyncio.sleep(0.035)

    def sync_blocking_helper() -> None:
        time.sleep(0.045)

    async def rogue_coroutine() -> None:
        sync_blocking_helper()

    with detector:
        await clean_async_task()
        clean_events = list(detector.events)
        detector.clear()
        await rogue_coroutine()
        blocker_events = list(detector.events)

    assert len(clean_events) == 0, f"Yielding asyncio.sleep should not trigger blocker: {clean_events}"
    assert len(blocker_events) >= 1
    assert any(
        "sync_blocking_helper" in e.blocking_callable
        or "rogue_coroutine" in e.coroutine_name
        or "sleep" in e.blocking_callable
        for e in blocker_events
    )
    assert max(e.duration_ms for e in blocker_events) >= 20.0


def test_differential_compiler_and_html_export() -> None:
    baseline = (
        "tid:1;task:Task-1;handle_req;fast_path 90\n"
        "tid:1;task:Task-1;handle_req;json.loads 10\n"
    )
    target = (
        "tid:1;task:Task-1;handle_req;fast_path 35\n"
        "tid:1;task:Task-1;handle_req;json.loads 65\n"
    )

    tree = compile_flamegraph_tree(target, use_rust_if_available=False)
    assert tree["name"] == "root"
    assert tree["value"] == 100

    diff = compile_differential_tree(baseline, target, use_rust_if_available=False)
    assert diff["value"] == 100
    regressions = compute_top_regressions(baseline, target)
    assert regressions[0]["frame"] == "json.loads"
    assert regressions[0]["delta_pct"] == 55.0

    hotspots = compute_function_stats({"tid:1;handle_req;json.loads": 65, "tid:1;handle_req;fast_path": 35})
    html = export_html_report(
        title="Test Report",
        tree=diff,
        hotspots=hotspots,
        regressions=regressions,
    )
    assert "Test Report" in html
    assert "json.loads" in html


def test_external_sampler_detects_hidden_sleep_and_hung_dump(tmp_path: Path) -> None:
    port = _free_port()
    env = {"TARGET_HOST": "127.0.0.1", "TARGET_PORT": str(port), **dict(__import__("os").environ)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "target_app.app"],
        cwd=str(ROOT_DIR),
        env=env,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        # Wait until target is up
        for _ in range(40):
            try:
                if httpx.get(f"{base_url}/health", timeout=0.3).status_code == 200:
                    break
            except httpx.RequestError:
                time.sleep(0.15)

        # Drive /api/hidden-sleep in a background thread while Tachyon attaches externally
        stop_load = threading.Event()

        def drive_hidden_sleep() -> None:
            with httpx.Client(timeout=2.0) as client:
                while not stop_load.is_set():
                    try:
                        client.get(f"{base_url}/api/hidden-sleep")
                    except httpx.RequestError:
                        pass

        load_thread = threading.Thread(target=drive_hidden_sleep, daemon=True)
        load_thread.start()
        try:
            sampler = TachyonSampler(
                proc.pid,
                rate_hz=400,
                async_aware=True,
                async_mode="hybrid",
                blocker_threshold_ms=20.0,
            )
            result = sampler.sample_duration(duration_sec=1.5)
        finally:
            stop_load.set()
            load_thread.join(timeout=2.0)

        assert result.total_samples > 100
        folded_keys = "\n".join(result.folded_stacks.keys())
        assert "_legacy_sync_cache_lookup" in folded_keys or "_fetch_session_metadata" in folded_keys
        assert len(result.blocker_alerts) >= 1

        # Verify one-shot dump & HungProcessWatchdog on simulated hang
        dump = capture_one_shot_dump(proc.pid, async_aware=True, all_threads=True)
        assert len(dump["os_threads"]) >= 2  # Event loop + BackgroundMetricsWorker

        hang_thread = threading.Thread(
            target=lambda: httpx.post(f"{base_url}/api/hang?seconds=1.5", timeout=4.0),
            daemon=True,
        )
        hang_thread.start()
        time.sleep(0.2)

        watchdog = HungProcessWatchdog(
            proc.pid,
            f"{base_url}/health",
            output_dir=tmp_path / "hung_dumps",
            timeout_sec=0.35,
            cooldown_sec=0.0,
        )
        record = watchdog.check_once()
        hang_thread.join(timeout=4.0)

        assert record is not None
        assert Path(record.json_path).is_file()
        assert Path(record.text_path).is_file()
        assert record.os_thread_count >= 2
    finally:
        proc.terminate()
        proc.wait(timeout=5.0)


def test_apm_server_rest_and_websocket() -> None:
    with TestClient(app) as client:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert root_resp.json()["service"] == "TachyonPulse Backend API"

        status_resp = client.get("/api/status")
        assert status_resp.status_code == 200
        assert "sampling_active" in status_resp.json()

        with client.websocket_connect("/ws/stream") as ws:
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "flamegraph_update"
