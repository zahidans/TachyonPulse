"""Mid-Project Review & Full Verification Script:
1. Overhead Audit: Benchmarked throughput degradation with TachyonPulse attached (< 2%).
2. Detection Check: Pinpoints hidden 55ms time.sleep() inside async def without target edits.
3. Differential Baseline/Target Snapshot generation (Commit A vs Commit B).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from tachyon_pulse.compiler import compute_top_regressions
from tachyon_pulse.sampler import TachyonSampler


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _benchmark_rps(url: str, duration_sec: float = 3.0, concurrency: int = 8) -> float:
    count = 0
    lock = threading.Lock()
    stop = threading.Event()

    def worker() -> None:
        nonlocal count
        local = 0
        with httpx.Client(timeout=2.0) as client:
            while not stop.is_set():
                r = client.get(url)
                if r.status_code == 200:
                    local += 1
        with lock:
            count += local

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(concurrency)]
    start = time.perf_counter()
    for t in threads:
        t.start()
    time.sleep(duration_sec)
    stop.set()
    for t in threads:
        t.join(timeout=2.0)
    elapsed = time.perf_counter() - start
    return count / elapsed


def main() -> None:
    port = _free_port()
    env = os.environ.copy()
    env["TARGET_HOST"] = "127.0.0.1"
    env["TARGET_PORT"] = str(port)

    proc = subprocess.Popen(
        [sys.executable, "-m", "target_app.app"],
        cwd=str(ROOT_DIR),
        env=env,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(40):
            try:
                if httpx.get(f"{base_url}/health", timeout=0.3).status_code == 200:
                    break
            except httpx.RequestError:
                time.sleep(0.15)

        # Warmup
        _benchmark_rps(f"{base_url}/api/fast?work_us=250", duration_sec=1.0, concurrency=4)

        print("=== 1. Overhead Audit (Target FastAPI service with vs without TachyonPulse) ===")
        baseline_rps = _benchmark_rps(f"{base_url}/api/fast?work_us=250", duration_sec=3.0, concurrency=6)

        prof_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "tachyon_pulse",
                "attach",
                str(proc.pid),
                "-d",
                "3.4",
                "-r",
                "200",
                "--async-mode",
                "running",
            ],
            cwd=str(ROOT_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.25)
        attached_rps = _benchmark_rps(f"{base_url}/api/fast?work_us=250", duration_sec=3.0, concurrency=6)
        prof_proc.wait(timeout=10.0)

        degradation_pct = ((baseline_rps - attached_rps) / baseline_rps) * 100.0
        print(f"  Unprofiled throughput : {baseline_rps:.1f} req/s")
        print(f"  Attached (200Hz ext)  : {attached_rps:.1f} req/s")
        print(f"  Throughput delta      : {degradation_pct:.2f}%")

        print("\n=== 2. Detection Check (Hidden 55ms blocking time.sleep() inside async def) ===")
        sampler = TachyonSampler(proc.pid, rate_hz=400, async_aware=True, async_mode="hybrid")
        stop_load = threading.Event()

        def drive_hidden() -> None:
            with httpx.Client(timeout=2.0) as client:
                while not stop_load.is_set():
                    client.get(f"{base_url}/api/hidden-sleep")

        lt = threading.Thread(target=drive_hidden, daemon=True)
        lt.start()
        try:
            det_res = sampler.sample_duration(duration_sec=1.5)
        finally:
            stop_load.set()
            lt.join(timeout=2.0)

        print(f"  Samples captured      : {det_res.total_samples}")
        print(f"  Blocker alerts (>20ms): {len(det_res.blocker_alerts)}")
        for alert in det_res.blocker_alerts[:3]:
            print(f"    -> [{alert.duration_ms}ms] {alert.blocking_function} :: {' -> '.join(alert.stack_trace[-5:])}")

        print("\n=== 3. Differential Snapshots (Commit A Baseline vs Commit B Regressed) ===")
        snapshots_dir = ROOT_DIR / "snapshots"
        snapshots_dir.mkdir(parents=True, exist_ok=True)

        def capture_profile(mode: str, out_name: str) -> dict[str, int]:
            httpx.post(f"{base_url}/api/profile/{mode}", timeout=2.0)
            stop_w = threading.Event()

            def drive_work() -> None:
                with httpx.Client(timeout=3.0) as client:
                    while not stop_w.is_set():
                        client.get(f"{base_url}/api/work?profile={mode}")

            wt = threading.Thread(target=drive_work, daemon=True)
            wt.start()
            try:
                res = sampler.sample_duration(duration_sec=2.0)
            finally:
                stop_w.set()
                wt.join(timeout=2.0)
            res.write_folded(str(snapshots_dir / f"{out_name}.folded"))
            return res.folded_stacks

        base_folded = capture_profile("baseline", "commit_a_baseline")
        reg_folded = capture_profile("regressed", "commit_b_regressed")
        regs = compute_top_regressions(base_folded, reg_folded, limit=5)
        print("  Saved snapshots/commit_a_baseline.folded & snapshots/commit_b_regressed.folded")
        for r in regs:
            sign = "+" if r["delta_pct"] > 0 else ""
            print(f"    {sign}{r['delta_pct']:6.2f}% | {r['frame']}")
    finally:
        proc.terminate()
        proc.wait(timeout=5.0)


if __name__ == "__main__":
    main()
