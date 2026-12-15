"""Async-aware stack walking & reconstruction over Python 3.15 Tachyon frames.

Cleanly reconstructs coroutine await chains alongside standard OS thread dumps
using Python 3.15's `_remote_debugging` / `profiling.sampling` structures.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, asdict
from typing import Any

from profiling.sampling.collector import (
    extract_lineno,
    filter_internal_frames,
    iter_async_frames,
)
from profiling.sampling.constants import (
    THREAD_STATUS_GIL_REQUESTED,
    THREAD_STATUS_HAS_EXCEPTION,
    THREAD_STATUS_HAS_GIL,
    THREAD_STATUS_MAIN_THREAD,
    THREAD_STATUS_ON_CPU,
)


@dataclass(slots=True)
class NormalizedFrame:
    filename: str
    lineno: int
    funcname: str
    opcode: str | None = None

    @property
    def short_file(self) -> str:
        if not self.filename or self.filename == "~":
            return self.filename
        if self.filename == "<task>":
            return "<task>"
        return os.path.basename(self.filename)

    def to_folded_token(self) -> str:
        if self.filename == "<task>":
            return f"task:{self.funcname}"
        if self.filename == "~" and self.lineno == 0:
            return self.funcname
        if self.lineno > 0:
            return f"{self.short_file}:{self.funcname}:{self.lineno}"
        return f"{self.short_file}:{self.funcname}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ReconstructedStack:
    kind: str  # "async_task" or "os_thread"
    thread_id: int | None
    task_name: str | None
    status_labels: list[str]
    frames: list[NormalizedFrame]  # root -> leaf order

    def to_folded_line(self) -> str:
        if self.kind == "async_task":
            prefix = [f"tid:{self.thread_id}" if self.thread_id is not None else "tid:unknown"]
        else:
            prefix = [f"thread:{self.thread_id}" if self.thread_id is not None else "thread:unknown"]
        tokens = prefix + [frame.to_folded_token() for frame in self.frames]
        return ";".join(tokens)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "thread_id": self.thread_id,
            "task_name": self.task_name,
            "status_labels": self.status_labels,
            "frames": [f.to_dict() for f in self.frames],
        }


def _extract_frame_fields(frame: Any) -> NormalizedFrame:
    if isinstance(frame, tuple):
        filename = frame[0] if len(frame) > 0 else ""
        location = frame[1] if len(frame) > 1 else None
        funcname = frame[2] if len(frame) > 2 else "<unknown>"
        opcode = frame[3] if len(frame) > 3 else None
    else:
        filename = getattr(frame, "filename", "") or ""
        location = getattr(frame, "location", None)
        funcname = getattr(frame, "qualname", None) or getattr(frame, "funcname", "<unknown>")
        opcode = getattr(frame, "opcode", None)

    lineno = extract_lineno(location)
    op_str = str(opcode) if opcode is not None else None
    return NormalizedFrame(
        filename=filename,
        lineno=lineno,
        funcname=funcname,
        opcode=op_str,
    )


def decode_thread_status(status: int | None) -> list[str]:
    if status is None:
        return []
    labels: list[str] = []
    if status & THREAD_STATUS_MAIN_THREAD:
        labels.append("main_thread")
    if status & THREAD_STATUS_HAS_GIL:
        labels.append("has_gil")
    if status & THREAD_STATUS_ON_CPU:
        labels.append("on_cpu")
    if status & THREAD_STATUS_GIL_REQUESTED:
        labels.append("waiting_for_gil")
    if status & THREAD_STATUS_HAS_EXCEPTION:
        labels.append("has_exception")
    if not labels:
        labels.append("idle")
    return labels


def reconstruct_async_stacks(awaited_info_list: list[Any]) -> list[ReconstructedStack]:
    """Reconstruct root-to-leaf coroutine await chains from Python 3.15 AwaitedInfo."""
    if not awaited_info_list:
        return []

    stacks: list[ReconstructedStack] = []
    for raw_frames, thread_id, leaf_id in iter_async_frames(awaited_info_list):
        cleaned = filter_internal_frames(raw_frames)
        if not cleaned:
            continue
        # iter_async_frames returns leaf-to-root; reverse to root-to-leaf for flamegraphs
        normalized = [_extract_frame_fields(f) for f in reversed(cleaned)]
        task_name = None
        for f in normalized:
            if f.filename == "<task>":
                task_name = f.funcname
                break
        if task_name is None:
            task_name = f"Task-{leaf_id}"
        stacks.append(
            ReconstructedStack(
                kind="async_task",
                thread_id=thread_id,
                task_name=task_name,
                status_labels=["async_task"],
                frames=normalized,
            )
        )
    return stacks


def reconstruct_thread_stacks(interpreter_info_list: list[Any]) -> list[ReconstructedStack]:
    """Reconstruct root-to-leaf OS thread stacks from Python 3.15 InterpreterInfo."""
    if not interpreter_info_list:
        return []

    stacks: list[ReconstructedStack] = []
    for interp in interpreter_info_list:
        for thread_info in getattr(interp, "threads", ()):
            raw_frames = getattr(thread_info, "frame_info", None) or []
            cleaned = filter_internal_frames(raw_frames)
            if not cleaned:
                continue
            normalized = [_extract_frame_fields(f) for f in reversed(cleaned)]
            stacks.append(
                ReconstructedStack(
                    kind="os_thread",
                    thread_id=getattr(thread_info, "thread_id", None),
                    task_name=None,
                    status_labels=decode_thread_status(getattr(thread_info, "status", None)),
                    frames=normalized,
                )
            )
    return stacks


def reconstruct_stacks(raw_sample: list[Any]) -> list[ReconstructedStack]:
    """Auto-detect sync vs async Python 3.15 sample payload and reconstruct stacks."""
    if not raw_sample:
        return []
    if hasattr(raw_sample[0], "awaited_by"):
        return reconstruct_async_stacks(raw_sample)
    return reconstruct_thread_stacks(raw_sample)
