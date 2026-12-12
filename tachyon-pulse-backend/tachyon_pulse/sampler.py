"""External Sampler Engine wrapping Python 3.15's Tachyon (`profiling.sampling`).

Attaches externally to live Python PIDs without pausing the target interpreter,
sampling both OS thread stacks and asyncio task await trees, and detecting
sustained synchronous event-loop blockers from consecutive stack samples.
"""

from __future__ import annotations

import collections
import os
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Callable

import _remote_debugging
from profiling.sampling.collector import Collector
from profiling.sampling.constants import (
    PROFILING_MODE_ALL,
    PROFILING_MODE_CPU,
    PROFILING_MODE_EXCEPTION,
    PROFILING_MODE_GIL,
    PROFILING_MODE_WALL,
)
from profiling.sampling.sample import SampleProfiler

from .async_walker import (
    ReconstructedStack,
    reconstruct_async_stacks,
    reconstruct_thread_stacks,
)

MODE_MAP = {
    "wall": PROFILING_MODE_WALL,
    "cpu": PROFILING_MODE_CPU,
    "gil": PROFILING_MODE_GIL,
    "exception": PROFILING_MODE_EXCEPTION,
    "all": PROFILING_MODE_ALL,
}

# Frames that represent legitimate idle waiting (not event-loop blockers)
_IDLE_WAIT_MARKERS = (
    "select.py",
    "selectors.py",
    "windows_events.py",
    "proactor_events.py",
    "base_events.py",
    "asyncio\\tasks.py",
    "asyncio/tasks.py",
    "threading.py",
    "queue.py",
    "socketserver.py",
    "_run_once",
    "poll",
    "select",
    "accept",
    "wait",
)


def resolve_target_pid(pid: int) -> int:
    """Resolve Windows venvlauncher wrapper PIDs to the actual Python child PID."""
    if os.name == "nt":
        try:
            children = _remote_debugging.get_child_pids(pid, recursive=False)
            py_children = [c for c in children if _remote_debugging.is_python_process(c)]
            if len(py_children) == 1:
                return py_children[0]
        except (OSError, RuntimeError):
            pass
    return pid


def _is_idle_frame(filename: str, funcname: str) -> bool:
    lower_file = filename.lower()
    lower_func = funcname.lower()
    if any(m in lower_file for m in ("selectors.py", "windows_events.py", "proactor_events.py")):
        return True
    if "asyncio" in lower_file and lower_func in {"sleep", "_run_once", "run_forever", "select"}:
        return True
    if "threading.py" in lower_file and lower_func in {"wait", "_wait_for_tstate_lock", "join"}:
        return True
    return False


@dataclass(slots=True)
class BlockerAlert:
    timestamp: float
    thread_id: int | None
    task_name: str | None
    blocking_function: str
    filename: str
    lineno: int
    duration_ms: float
    sample_count: int
    stack_trace: list[str]
    source: str = "external_tachyon_sampler"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SamplingResult:
    pid: int
    duration_sec: float
    sample_rate_hz: float
    total_samples: int
    failed_samples: int
    async_mode: str
    folded_stacks: dict[str, int] = field(default_factory=dict)
    blocker_alerts: list[BlockerAlert] = field(default_factory=list)
    captured_at: float = field(default_factory=time.time)

    def write_folded(self, path: str) -> None:
        lines = sorted(self.folded_stacks.items(), key=lambda kv: (-kv[1], kv[0]))
        with open(path, "w", encoding="utf-8", errors="surrogatepass") as fh:
            for stack, count in lines:
                fh.write(f"{stack} {count}\n")

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "duration_sec": round(self.duration_sec, 4),
            "sample_rate_hz": round(self.sample_rate_hz, 2),
            "total_samples": self.total_samples,
            "failed_samples": self.failed_samples,
            "async_mode": self.async_mode,
            "unique_stacks": len(self.folded_stacks),
            "folded_stacks": self.folded_stacks,
            "blocker_alerts": [a.to_dict() for a in self.blocker_alerts],
            "captured_at": self.captured_at,
        }


class TachyonPulseCollector(Collector):
    """Aggregates folded stacks and detects sustained event-loop blockers."""

    aggregating = False

    def __init__(
        self,
        sample_interval_usec: int,
        *,
        blocker_threshold_ms: float = 20.0,
        on_blocker: Callable[[BlockerAlert], None] | None = None,
    ) -> None:
        self.sample_interval_usec = sample_interval_usec
        self.blocker_threshold_ms = blocker_threshold_ms
        self.on_blocker = on_blocker

        self.stack_counter: collections.Counter[str] = collections.Counter()
        self.total_samples = 0
        self.failed_samples = 0
        self.blocker_alerts: list[BlockerAlert] = []

        # Track consecutive identical leaf streaks per (kind, thread_id)
        self._streaks: dict[tuple[str, int | None], dict[str, Any]] = {}

    def collect(self, stack_frames: list[Any], timestamps_us: list[int] | None = None) -> None:
        weight = len(timestamps_us) if timestamps_us else 1
        self.total_samples += weight

        if not stack_frames:
            return

        now = time.perf_counter()
        if hasattr(stack_frames[0], "awaited_by"):
            reconstructed = reconstruct_async_stacks(stack_frames)
        else:
            reconstructed = reconstruct_thread_stacks(stack_frames)

        self._record_stacks(reconstructed, weight=weight, now=now)

    def collect_reconstructed(self, stacks: list[ReconstructedStack], weight: int = 1) -> None:
        self.total_samples += weight
        self._record_stacks(stacks, weight=weight, now=time.perf_counter())

    def _record_stacks(
        self,
        stacks: list[ReconstructedStack],
        *,
        weight: int,
        now: float,
    ) -> None:
        seen_keys: set[tuple[str, int | None]] = set()
        for stack in stacks:
            if not stack.frames:
                continue
            folded = stack.to_folded_line()
            self.stack_counter[folded] += weight

            # Detect sustained synchronous blockers on async tasks or main thread
            is_event_loop_candidate = stack.kind == "async_task" or "main_thread" in stack.status_labels
            if not is_event_loop_candidate:
                continue

            leaf = stack.frames[-1]
            if _is_idle_frame(leaf.filename, leaf.funcname):
                continue

            # Ignore pure asyncio coroutine frame if only awaiting
            key = (stack.kind, stack.thread_id, stack.task_name)
            seen_keys.add(key)
            sig = f"{leaf.filename}:{leaf.funcname}:{leaf.lineno}"

            streak = self._streaks.get(key)
            if streak and streak["sig"] == sig:
                streak["count"] += weight
                streak["last_ts"] = now
                streak["stack"] = stack
            else:
                self._flush_streak(key)
                self._streaks[key] = {
                    "sig": sig,
                    "start_ts": now,
                    "last_ts": now,
                    "count": weight,
                    "stack": stack,
                    "leaf": leaf,
                }

        # Flush any streak that did not continue in this sample
        for key in list(self._streaks.keys()):
            if key not in seen_keys:
                self._flush_streak(key)

    def _flush_streak(self, key: tuple[str, int | None]) -> None:
        streak = self._streaks.pop(key, None)
        if not streak or streak["count"] < 2:
            return
        elapsed_ms = (streak["last_ts"] - streak["start_ts"]) * 1000.0
        # Also estimate minimum duration from sample interval if timestamps are tight
        est_ms = max(elapsed_ms, (streak["count"] * self.sample_interval_usec) / 1000.0)
        if est_ms >= self.blocker_threshold_ms:
            stack: ReconstructedStack = streak["stack"]
            leaf = streak["leaf"]
            alert = BlockerAlert(
                timestamp=time.time(),
                thread_id=stack.thread_id,
                task_name=stack.task_name,
                blocking_function=leaf.funcname,
                filename=leaf.filename,
                lineno=leaf.lineno,
                duration_ms=round(est_ms, 2),
                sample_count=streak["count"],
                stack_trace=[f.to_folded_token() for f in stack.frames],
            )
            self.blocker_alerts.append(alert)
            if self.on_blocker is not None:
                self.on_blocker(alert)

    def finalize(self) -> None:
        for key in list(self._streaks.keys()):
            self._flush_streak(key)

    def collect_failed_sample(self) -> None:
        self.failed_samples += 1

    def export(self, filename: str) -> bool:
        self.finalize()
        lines = sorted(self.stack_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        with open(filename, "w", encoding="utf-8", errors="surrogatepass") as fh:
            for stack, count in lines:
                fh.write(f"{stack} {count}\n")
        return bool(lines)


class TachyonSampler:
    """High-frequency statistical sampler attaching externally to live Python 3.15 PIDs."""

    def __init__(
        self,
        pid: int,
        *,
        rate_hz: int = 500,
        all_threads: bool = True,
        async_aware: bool = True,
        async_mode: str = "hybrid",  # "running", "all", "hybrid", or "threads"
        mode: str = "wall",
        native: bool = False,
        gc: bool = True,
        opcodes: bool = False,
        blocking: bool = False,
        blocker_threshold_ms: float = 20.0,
    ) -> None:
        self.raw_pid = pid
        self.pid = resolve_target_pid(pid)
        self.rate_hz = max(10, min(rate_hz, 10000))
        self.sample_interval_usec = int(1_000_000 / self.rate_hz)
        self.all_threads = all_threads
        self.async_aware = async_aware
        self.async_mode = async_mode if async_aware else "threads"
        self.mode_name = mode
        self.mode = MODE_MAP.get(mode, PROFILING_MODE_WALL)
        self.native = native
        self.gc = gc
        self.opcodes = opcodes
        self.blocking = blocking
        self.blocker_threshold_ms = blocker_threshold_ms

    def _create_profiler(self) -> SampleProfiler:
        # PROFILING_MODE_ALL ensures threads aren't filtered out when we want full dumps
        skip_non_matching = self.mode != PROFILING_MODE_ALL
        return SampleProfiler(
            self.pid,
            self.sample_interval_usec,
            all_threads=self.all_threads,
            mode=self.mode,
            native=self.native,
            gc=self.gc,
            opcodes=self.opcodes,
            skip_non_matching_threads=skip_non_matching,
            collect_stats=False,
            blocking=self.blocking,
        )

    def sample_duration(
        self,
        duration_sec: float = 2.0,
        *,
        on_blocker: Callable[[BlockerAlert], None] | None = None,
    ) -> SamplingResult:
        """Attach to target PID and collect samples for `duration_sec` seconds."""
        profiler = self._create_profiler()
        collector = TachyonPulseCollector(
            self.sample_interval_usec,
            blocker_threshold_ms=self.blocker_threshold_ms,
            on_blocker=on_blocker,
        )

        start = time.perf_counter()
        if self.async_mode in ("running", "all", "threads"):
            async_arg: str | bool = False if self.async_mode == "threads" else self.async_mode
            profiler.sample(collector, duration_sec=duration_sec, async_aware=async_arg)
            elapsed = max(time.perf_counter() - start, 1e-6)
            collector.finalize()
            return SamplingResult(
                pid=self.pid,
                duration_sec=elapsed,
                sample_rate_hz=collector.total_samples / elapsed,
                total_samples=collector.total_samples,
                failed_samples=collector.failed_samples,
                async_mode=self.async_mode,
                folded_stacks=dict(collector.stack_counter),
                blocker_alerts=collector.blocker_alerts,
            )

        interval_sec = self.sample_interval_usec / 1_000_000.0
        next_tick = start
        samples_taken = 0

        while True:
            now = time.perf_counter()
            if now - start >= duration_sec:
                break
            if next_tick > now:
                sleep_for = (next_tick - now) * 0.9
                if sleep_for > 0.0001:
                    time.sleep(sleep_for)
                continue

            try:
                # Capture running async task stack (includes sync helpers inside coroutines)
                running_async = profiler.dump_stack(async_aware="running")
                stacks = reconstruct_async_stacks(running_async)
                # Sample OS threads every 10th tick to capture background workers cheaply
                if samples_taken % 10 == 0:
                    os_threads = profiler.dump_stack(async_aware=None)
                    thread_stacks = reconstruct_thread_stacks(os_threads)
                    async_tids = {s.thread_id for s in stacks if s.thread_id is not None}
                    for ts in thread_stacks:
                        if ts.thread_id not in async_tids or "main_thread" not in ts.status_labels:
                            stacks.append(ts)
                collector.collect_reconstructed(stacks, weight=1)
                samples_taken += 1
            except ProcessLookupError:
                break
            except (RuntimeError, UnicodeDecodeError, MemoryError, OSError):
                collector.collect_failed_sample()

            next_tick += interval_sec

        elapsed = max(time.perf_counter() - start, 1e-6)
        collector.finalize()

        return SamplingResult(
            pid=self.pid,
            duration_sec=elapsed,
            sample_rate_hz=samples_taken / elapsed,
            total_samples=collector.total_samples,
            failed_samples=collector.failed_samples,
            async_mode=self.async_mode,
            folded_stacks=dict(collector.stack_counter),
            blocker_alerts=collector.blocker_alerts,
        )


def capture_one_shot_dump(
    pid: int,
    *,
    async_aware: bool = True,
    all_threads: bool = True,
    native: bool = False,
) -> dict[str, Any]:
    """Capture a one-shot OS thread + asyncio coroutine await-tree dump."""
    resolved_pid = resolve_target_pid(pid)
    profiler = SampleProfiler(
        resolved_pid,
        sample_interval_usec=1000,
        all_threads=all_threads,
        mode=PROFILING_MODE_ALL,
        native=native,
        gc=True,
        skip_non_matching_threads=False,
        blocking=False,
    )

    os_raw = profiler.dump_stack(async_aware=None)
    os_stacks = [s.to_dict() for s in reconstruct_thread_stacks(os_raw)]

    async_stacks: list[dict[str, Any]] = []
    if async_aware:
        running_raw = profiler.dump_stack(async_aware="running")
        awaited_raw = profiler.dump_stack(async_aware="all")
        seen_signatures: set[str] = set()
        for s in reconstruct_async_stacks(running_raw) + reconstruct_async_stacks(awaited_raw):
            sig = s.to_folded_line()
            if sig not in seen_signatures:
                seen_signatures.add(sig)
                async_stacks.append(s.to_dict())

    return {
        "pid": resolved_pid,
        "captured_at": time.time(),
        "os_threads": os_stacks,
        "async_tasks": async_stacks,
    }
