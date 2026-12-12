"""Hung-Process Snapshot Watchdog.

Periodically probes a target service's health-check endpoint. Whenever the health
check times out (or fails), it triggers an automated one-shot external stack
dump via Python 3.15 Tachyon (`capture_one_shot_dump`), saving full OS thread
and coroutine await-chain tracebacks for post-mortem analysis.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable

import httpx

from .sampler import capture_one_shot_dump


@dataclass
class HungSnapshotRecord:
    snapshot_id: str
    pid: int
    health_url: str
    reason: str
    timeout_sec: float
    captured_at: float
    json_path: str
    text_path: str
    os_thread_count: int
    async_task_count: int
    dump: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def format_dump_text(dump: dict[str, Any], *, reason: str = "") -> str:
    """Render a human-readable post-mortem traceback report from a one-shot dump."""
    lines: list[str] = [
        f"=== TachyonPulse Hung-Process Snapshot (PID {dump.get('pid')}) ===",
        f"Captured At: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(dump.get('captured_at', time.time())))}",
    ]
    if reason:
        lines.append(f"Trigger Reason: {reason}")
    lines.append("")

    async_tasks = dump.get("async_tasks", [])
    lines.append(f"--- Asyncio Coroutine Await Chains ({len(async_tasks)}) ---")
    if not async_tasks:
        lines.append("  (no active asyncio tasks captured)")
    for idx, task in enumerate(async_tasks, start=1):
        lines.append(f"[Task #{idx}] {task.get('task_name')} (tid={task.get('thread_id')})")
        for frame in task.get("frames", []):
            lines.append(
                f"    at {frame.get('funcname')} ({frame.get('filename')}:{frame.get('lineno')})"
            )
    lines.append("")

    os_threads = dump.get("os_threads", [])
    lines.append(f"--- OS Thread Stacks ({len(os_threads)}) ---")
    for thread in os_threads:
        status = ", ".join(thread.get("status_labels", [])) or "unknown"
        lines.append(f"[Thread {thread.get('thread_id')}] status=[{status}]")
        for frame in thread.get("frames", []):
            lines.append(
                f"    at {frame.get('funcname')} ({frame.get('filename')}:{frame.get('lineno')})"
            )
    lines.append("")
    return "\n".join(lines)


class HungProcessWatchdog:
    """Health-check monitor that triggers one-shot Tachyon dumps on timeout."""

    def __init__(
        self,
        pid: int,
        health_url: str,
        *,
        output_dir: str | Path = "snapshots/hung_dumps",
        timeout_sec: float = 1.0,
        poll_interval_sec: float = 1.5,
        cooldown_sec: float = 5.0,
        on_snapshot: Callable[[HungSnapshotRecord], None] | None = None,
    ) -> None:
        self.pid = pid
        self.health_url = health_url
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.timeout_sec = timeout_sec
        self.poll_interval_sec = poll_interval_sec
        self.cooldown_sec = cooldown_sec
        self.on_snapshot = on_snapshot
        self._last_dump_at = 0.0
        self.records: list[HungSnapshotRecord] = []

    def check_once(self) -> HungSnapshotRecord | None:
        """Probe health_url once; on timeout/error, capture and persist a dump."""
        try:
            with httpx.Client(timeout=self.timeout_sec) as client:
                resp = client.get(self.health_url)
                if resp.status_code < 500:
                    return None
                reason = f"HTTP {resp.status_code} from {self.health_url}"
        except httpx.TimeoutException:
            reason = f"Health check timed out after {self.timeout_sec:.2f}s ({self.health_url})"
        except httpx.RequestError as exc:
            reason = f"Health check connection error: {exc}"

        now = time.time()
        if now - self._last_dump_at < self.cooldown_sec:
            return None
        return self.trigger_dump(reason=reason)

    def trigger_dump(self, *, reason: str = "manual_trigger") -> HungSnapshotRecord:
        now = time.time()
        self._last_dump_at = now
        snapshot_id = f"hung_{self.pid}_{int(now * 1000)}"
        dump = capture_one_shot_dump(self.pid, async_aware=True, all_threads=True)

        json_path = self.output_dir / f"{snapshot_id}.json"
        text_path = self.output_dir / f"{snapshot_id}.txt"

        payload = {
            "snapshot_id": snapshot_id,
            "pid": dump.get("pid", self.pid),
            "health_url": self.health_url,
            "reason": reason,
            "timeout_sec": self.timeout_sec,
            "captured_at": dump.get("captured_at", now),
            "dump": dump,
        }
        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        text_path.write_text(format_dump_text(dump, reason=reason), encoding="utf-8")

        record = HungSnapshotRecord(
            snapshot_id=snapshot_id,
            pid=dump.get("pid", self.pid),
            health_url=self.health_url,
            reason=reason,
            timeout_sec=self.timeout_sec,
            captured_at=dump.get("captured_at", now),
            json_path=str(json_path),
            text_path=str(text_path),
            os_thread_count=len(dump.get("os_threads", [])),
            async_task_count=len(dump.get("async_tasks", [])),
            dump=dump,
        )
        self.records.append(record)
        if self.on_snapshot is not None:
            self.on_snapshot(record)
        return record
