"""PEP 669 (`sys.monitoring`) Event-Loop Blocker Detector.

Monitors Python frame execution (`PY_START`, `PY_RESUME`, `PY_RETURN`, `PY_YIELD`,
`PY_UNWIND`) and C calls (`CALL`, `C_RETURN`, `C_RAISE`) on the asyncio event loop
thread to pinpoint exact coroutines and synchronous functions that hold the event
loop longer than a configurable threshold (default 20ms).
"""

from __future__ import annotations

import inspect
import os
import sys
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any, Callable


@dataclass(slots=True)
class MonitoringBlockerEvent:
    timestamp: float
    coroutine_name: str
    blocking_callable: str
    filename: str
    lineno: int
    duration_ms: float
    threshold_ms: float
    call_stack: list[str]
    source: str = "sys.monitoring"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_coroutine_code(code: Any) -> bool:
    return bool(code.co_flags & (inspect.CO_COROUTINE | inspect.CO_ITERABLE_COROUTINE | inspect.CO_ASYNC_GENERATOR))


def _format_callable(obj: Any) -> str:
    mod = getattr(obj, "__module__", None)
    qual = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None) or repr(obj)
    if mod and mod != "builtins":
        return f"{mod}.{qual}"
    return str(qual)


class EventLoopBlockerDetector:
    """Zero-instrumentation-overhead PEP 669 event-loop stall detector."""

    def __init__(
        self,
        *,
        threshold_ms: float = 20.0,
        tool_id: int | None = None,
        loop_thread_id: int | None = None,
        track_c_calls: bool = True,
        on_blocker: Callable[[MonitoringBlockerEvent], None] | None = None,
        max_events: int = 200,
    ) -> None:
        self.threshold_ms = threshold_ms
        self.tool_id = tool_id
        self.loop_thread_id = loop_thread_id
        self.track_c_calls = track_c_calls
        self.on_blocker = on_blocker

        self._active = False
        self._stacks: dict[int, list[tuple[Any, float, bool]]] = {}
        self._c_calls: dict[int, list[tuple[str, float, Any]]] = {}
        self._events: deque[MonitoringBlockerEvent] = deque(maxlen=max_events)
        self._lock = threading.Lock()

    @property
    def events(self) -> list[MonitoringBlockerEvent]:
        with self._lock:
            return list(self._events)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def _acquire_tool_id(self) -> int:
        if self.tool_id is not None:
            sys.monitoring.use_tool_id(self.tool_id, "tachyon_pulse_blocker_detector")
            return self.tool_id

        for candidate in (sys.monitoring.PROFILER_ID, 3, 4, 5, 2, 1):
            try:
                sys.monitoring.use_tool_id(candidate, "tachyon_pulse_blocker_detector")
                self.tool_id = candidate
                return candidate
            except ValueError:
                continue
        raise RuntimeError("No free sys.monitoring tool_id available")

    def start(self, *, loop_thread_id: int | None = None) -> None:
        if self._active:
            return
        if loop_thread_id is not None:
            self.loop_thread_id = loop_thread_id
        elif self.loop_thread_id is None:
            self.loop_thread_id = threading.get_ident()

        tid = self._acquire_tool_id()
        ev = sys.monitoring.events

        mask = ev.PY_START | ev.PY_RESUME | ev.PY_RETURN | ev.PY_YIELD | ev.PY_UNWIND
        if self.track_c_calls:
            mask |= ev.CALL | ev.C_RETURN | ev.C_RAISE

        sys.monitoring.register_callback(tid, ev.PY_START, self._on_py_enter)
        sys.monitoring.register_callback(tid, ev.PY_RESUME, self._on_py_enter)
        sys.monitoring.register_callback(tid, ev.PY_RETURN, self._on_py_exit)
        sys.monitoring.register_callback(tid, ev.PY_YIELD, self._on_py_yield)
        sys.monitoring.register_callback(tid, ev.PY_UNWIND, self._on_py_exit)
        if self.track_c_calls:
            sys.monitoring.register_callback(tid, ev.CALL, self._on_call)
            sys.monitoring.register_callback(tid, ev.C_RETURN, self._on_c_exit)
            sys.monitoring.register_callback(tid, ev.C_RAISE, self._on_c_exit)

        sys.monitoring.set_events(tid, mask)
        self._active = True

    def stop(self) -> None:
        if not self._active or self.tool_id is None:
            return
        ev = sys.monitoring.events
        sys.monitoring.set_events(self.tool_id, ev.NO_EVENTS)
        for event_code in (
            ev.PY_START,
            ev.PY_RESUME,
            ev.PY_RETURN,
            ev.PY_YIELD,
            ev.PY_UNWIND,
            ev.CALL,
            ev.C_RETURN,
            ev.C_RAISE,
        ):
            sys.monitoring.register_callback(self.tool_id, event_code, None)
        sys.monitoring.free_tool_id(self.tool_id)
        self._stacks.clear()
        self._c_calls.clear()
        self._active = False

    def __enter__(self) -> EventLoopBlockerDetector:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _is_monitored_thread(self) -> int | None:
        ident = threading.get_ident()
        if self.loop_thread_id is not None and ident != self.loop_thread_id:
            return None
        return ident

    def _on_py_enter(self, code: Any, instruction_offset: int) -> Any:
        ident = self._is_monitored_thread()
        if ident is None:
            return None
        # Skip internal asyncio event loop selector polling frames
        fn = code.co_filename
        name = code.co_name
        if "selectors.py" in fn or "windows_events.py" in fn or "proactor_events.py" in fn:
            return sys.monitoring.DISABLE
        if fn.endswith(("base_events.py", "runners.py")) and name in {
            "_run_once",
            "run_forever",
            "run_until_complete",
            "select",
        }:
            return None

        stack = self._stacks.setdefault(ident, [])
        stack.append((code, time.perf_counter(), _is_coroutine_code(code)))
        return None

    def _on_py_yield(self, code: Any, instruction_offset: int, retval: Any) -> None:
        ident = self._is_monitored_thread()
        if ident is None:
            return
        stack = self._stacks.get(ident)
        if not stack:
            return
        # Pop matching frame; yielding means the coroutine cooperated cleanly,
        # unless it spent > threshold_ms synchronously BEFORE yielding.
        self._pop_and_check(ident, stack, code)

    def _on_py_exit(self, code: Any, instruction_offset: int, arg: Any) -> None:
        ident = self._is_monitored_thread()
        if ident is None:
            return
        stack = self._stacks.get(ident)
        if not stack:
            return
        self._pop_and_check(ident, stack, code)

    def _on_call(self, code: Any, instruction_offset: int, callable_obj: Any, arg0: Any) -> None:
        ident = self._is_monitored_thread()
        if ident is None:
            return
        # Only track C/builtin calls (Python calls are tracked by PY_START)
        if hasattr(callable_obj, "__code__"):
            return
        caller_file = code.co_filename.lower()
        if any(
            m in caller_file
            for m in ("selectors.py", "windows_events.py", "proactor_events.py", "base_events.py")
        ):
            return
        c_stack = self._c_calls.setdefault(ident, [])
        c_stack.append((_format_callable(callable_obj), time.perf_counter(), code))

    def _on_c_exit(self, code: Any, instruction_offset: int, callable_obj: Any, arg0: Any) -> None:
        ident = self._is_monitored_thread()
        if ident is None:
            return
        c_stack = self._c_calls.get(ident)
        if not c_stack:
            return
        name, start_ts, caller_code = c_stack.pop()
        duration_ms = (time.perf_counter() - start_ts) * 1000.0
        if duration_ms < self.threshold_ms:
            return

        # Filter out legitimate event loop selector wait calls
        if "select" in name.lower() or "wait" in name.lower() and "asyncio" in caller_code.co_filename.lower():
            return
        if "sleep" in name.lower() and "asyncio" in caller_code.co_filename.lower():
            return

        py_stack = self._stacks.get(ident, [])
        coro_name = self._find_enclosing_coroutine(py_stack, caller_code)
        call_chain = [
            f"{os.path.basename(c.co_filename)}:{c.co_qualname}:{c.co_firstlineno}"
            for c, _, _ in py_stack[-8:]
        ] + [name]
        self._emit(
            MonitoringBlockerEvent(
                timestamp=time.time(),
                coroutine_name=coro_name,
                blocking_callable=name,
                filename=caller_code.co_filename,
                lineno=caller_code.co_firstlineno,
                duration_ms=round(duration_ms, 2),
                threshold_ms=self.threshold_ms,
                call_stack=call_chain,
            )
        )

    def _pop_and_check(self, ident: int, stack: list[tuple[Any, float, bool]], code: Any) -> None:
        now = time.perf_counter()
        idx = -1
        for i in range(len(stack) - 1, -1, -1):
            if stack[i][0] is code:
                idx = i
                break
        if idx == -1:
            return
        entry_code, start_ts, is_coro = stack[idx]
        del stack[idx:]

        duration_ms = (now - start_ts) * 1000.0
        if duration_ms < self.threshold_ms:
            return

        # Only report coroutine frames or top-level blocking sync helpers invoked by coroutines
        if not is_coro and not any(c_is_coro for _, _, c_is_coro in stack):
            return

        # Avoid duplicate spam if a C call inside this exact frame already fired within this slice
        if "asyncio" in entry_code.co_filename.lower():
            return

        coro_name = self._find_enclosing_coroutine(stack, entry_code)
        call_chain = [
            f"{os.path.basename(c.co_filename)}:{c.co_qualname}:{c.co_firstlineno}"
            for c, _, _ in stack[-8:]
        ] + [f"{os.path.basename(entry_code.co_filename)}:{entry_code.co_qualname}:{entry_code.co_firstlineno}"]

        self._emit(
            MonitoringBlockerEvent(
                timestamp=time.time(),
                coroutine_name=coro_name,
                blocking_callable=entry_code.co_qualname,
                filename=entry_code.co_filename,
                lineno=entry_code.co_firstlineno,
                duration_ms=round(duration_ms, 2),
                threshold_ms=self.threshold_ms,
                call_stack=call_chain,
            )
        )

    @staticmethod
    def _find_enclosing_coroutine(stack: list[tuple[Any, float, bool]], fallback_code: Any) -> str:
        for c, _, is_coro in reversed(stack):
            if is_coro:
                return c.co_qualname
        return fallback_code.co_qualname

    def _emit(self, event: MonitoringBlockerEvent) -> None:
        with self._lock:
            self._events.append(event)
        if self.on_blocker is not None:
            self.on_blocker(event)
