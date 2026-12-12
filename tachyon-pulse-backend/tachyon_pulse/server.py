"""TachyonPulse Live APM Backend (FastAPI + WebSockets).

Streams live 2-second D3-Flamegraph windows, Event-Loop Blocker alerts,
Differential Flamegraph comparisons, Hung-Process thread/coroutine dumps,
and exportable HTML performance reports.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psutil
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .compiler import (
    compile_differential_tree,
    compile_flamegraph_tree,
    compute_function_stats,
    compute_top_regressions,
    export_html_report,
    format_folded_text,
    parse_folded_text,
)
from .sampler import BlockerAlert, SamplingResult, TachyonSampler, capture_one_shot_dump
from .watchdog import HungProcessWatchdog


ROOT_DIR = Path(__file__).resolve().parent.parent
SNAPSHOTS_DIR = ROOT_DIR / "snapshots"
HUNG_DUMPS_DIR = SNAPSHOTS_DIR / "hung_dumps"


class AttachRequest(BaseModel):
    pid: int
    rate_hz: int = 500
    async_aware: bool = True
    async_mode: str = "hybrid"
    blocker_threshold_ms: float = 20.0
    health_url: str | None = None
    window_sec: float = 2.0


class SaveSnapshotRequest(BaseModel):
    name: str
    duration_sec: float | None = None


class TargetTriggerRequest(BaseModel):
    action: str
    param: str | None = None


class APMState:
    def __init__(self) -> None:
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        HUNG_DUMPS_DIR.mkdir(parents=True, exist_ok=True)

        self.attached_pid: int | None = None
        self.rate_hz: int = 500
        self.async_aware: bool = True
        self.async_mode: str = "hybrid"
        self.blocker_threshold_ms: float = 20.0
        self.health_url: str | None = None
        self.window_sec: float = 2.0
        self.sampling_active: bool = False

        self._stop_event = threading.Event()
        self._sampler_thread: threading.Thread | None = None
        self._watchdog_thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

        self.latest_tree: dict[str, Any] = {"name": "root", "value": 0, "children": []}
        self.latest_hotspots: list[dict[str, Any]] = []
        self.latest_folded: dict[str, int] = {}
        self.latest_stats: dict[str, Any] = {
            "sample_rate_hz": 0.0,
            "total_samples": 0,
            "failed_samples": 0,
            "unique_stacks": 0,
            "updated_at": None,
        }
        self.blocker_alerts: deque[dict[str, Any]] = deque(maxlen=100)
        self.hung_dumps: deque[dict[str, Any]] = deque(maxlen=30)
        self.clients: set[WebSocket] = set()

        # Optional managed target simulator process for one-click local demo
        self.target_proc: subprocess.Popen[bytes] | None = None
        self.target_port: int = int(os.getenv("TARGET_PORT", "8001"))

    def attach(self, req: AttachRequest) -> None:
        self.detach()
        if not psutil.pid_exists(req.pid):
            raise HTTPException(status_code=404, detail=f"PID {req.pid} does not exist")

        self.attached_pid = req.pid
        self.rate_hz = req.rate_hz
        self.async_aware = req.async_aware
        self.async_mode = req.async_mode
        self.blocker_threshold_ms = req.blocker_threshold_ms
        self.health_url = req.health_url
        self.window_sec = max(0.5, min(req.window_sec, 10.0))
        self.sampling_active = True
        self._stop_event.clear()

        self._sampler_thread = threading.Thread(
            target=self._run_sampling_loop,
            name="TachyonPulseSamplerLoop",
            daemon=True,
        )
        self._sampler_thread.start()

        if self.health_url:
            self._watchdog_thread = threading.Thread(
                target=self._run_watchdog_loop,
                name="TachyonPulseWatchdogLoop",
                daemon=True,
            )
            self._watchdog_thread.start()

    def detach(self) -> None:
        self.sampling_active = False
        self._stop_event.set()
        if self._sampler_thread and self._sampler_thread.is_alive():
            self._sampler_thread.join(timeout=3.0)
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            self._watchdog_thread.join(timeout=2.0)
        self._sampler_thread = None
        self._watchdog_thread = None

    def _emit_ws(self, payload: dict[str, Any]) -> None:
        if self._loop is None or self._loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._broadcast(payload), self._loop)

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        if not self.clients:
            return
        message = json.dumps(payload)
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def _run_sampling_loop(self) -> None:
        pid = self.attached_pid
        if pid is None:
            return
        sampler = TachyonSampler(
            pid,
            rate_hz=self.rate_hz,
            all_threads=True,
            async_aware=self.async_aware,
            async_mode=self.async_mode,
            blocker_threshold_ms=self.blocker_threshold_ms,
        )

        def on_blocker(alert: BlockerAlert) -> None:
            item = alert.to_dict()
            self.blocker_alerts.appendleft(item)
            self._emit_ws({"type": "blocker_alert", "alert": item})

        while not self._stop_event.is_set():
            if not psutil.pid_exists(pid):
                self.sampling_active = False
                self._emit_ws({"type": "process_exited", "pid": pid})
                break

            result: SamplingResult = sampler.sample_duration(
                duration_sec=self.window_sec,
                on_blocker=on_blocker,
            )
            tree = compile_flamegraph_tree(result.folded_stacks)
            hotspots = compute_function_stats(result.folded_stacks, limit=25)

            self.latest_folded = result.folded_stacks
            self.latest_tree = tree
            self.latest_hotspots = hotspots
            self.latest_stats = {
                "pid": result.pid,
                "sample_rate_hz": round(result.sample_rate_hz, 2),
                "total_samples": result.total_samples,
                "failed_samples": result.failed_samples,
                "unique_stacks": len(result.folded_stacks),
                "async_mode": result.async_mode,
                "updated_at": time.time(),
            }

            self._emit_ws(
                {
                    "type": "flamegraph_update",
                    "stats": self.latest_stats,
                    "tree": tree,
                    "hotspots": hotspots,
                    "recent_blockers": list(self.blocker_alerts)[:20],
                }
            )

    def _run_watchdog_loop(self) -> None:
        if self.attached_pid is None or not self.health_url:
            return
        watchdog = HungProcessWatchdog(
            self.attached_pid,
            self.health_url,
            output_dir=HUNG_DUMPS_DIR,
            timeout_sec=1.0,
            poll_interval_sec=1.5,
            cooldown_sec=5.0,
        )
        while not self._stop_event.is_set():
            record = watchdog.check_once()
            if record is not None:
                entry = record.to_dict()
                self.hung_dumps.appendleft(entry)
                self._emit_ws({"type": "hung_snapshot", "snapshot": entry})
            self._stop_event.wait(watchdog.poll_interval_sec)

    def spawn_target(self) -> int:
        if self.target_proc and self.target_proc.poll() is None:
            return self.target_proc.pid
        env = os.environ.copy()
        env["TARGET_HOST"] = "127.0.0.1"
        env["TARGET_PORT"] = str(self.target_port)
        self.target_proc = subprocess.Popen(
            [sys.executable, "-m", "target_app.app"],
            cwd=str(ROOT_DIR),
            env=env,
        )
        # Wait briefly until health endpoint responds
        health_url = f"http://127.0.0.1:{self.target_port}/health"
        for _ in range(25):
            if self.target_proc.poll() is not None:
                break
            try:
                resp = httpx.get(health_url, timeout=0.3)
                if resp.status_code == 200:
                    break
            except httpx.RequestError:
                pass
            time.sleep(0.2)
        return self.target_proc.pid

    def stop_target(self) -> None:
        if self.target_proc and self.target_proc.poll() is None:
            self.target_proc.terminate()
            try:
                self.target_proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self.target_proc.kill()
        self.target_proc = None


state = APMState()


@asynccontextmanager
async def lifespan(app: FastAPI):
    state._loop = asyncio.get_running_loop()
    auto_pid = os.getenv("TACHYON_ATTACH_PID")
    auto_health = os.getenv("TACHYON_HEALTH_URL")
    spawn_target = os.getenv("TACHYON_SPAWN_TARGET") == "1"

    if spawn_target and not auto_pid:
        pid = state.spawn_target()
        auto_pid = str(pid)
        auto_health = auto_health or f"http://127.0.0.1:{state.target_port}/health"

    if auto_pid:
        state.attach(AttachRequest(pid=int(auto_pid), health_url=auto_health))

    try:
        yield
    finally:
        state.detach()
        state.stop_target()


app = FastAPI(
    title="TachyonPulse APM Backend",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
    target_running = bool(state.target_proc and state.target_proc.poll() is None)
    return {
        "attached_pid": state.attached_pid,
        "sampling_active": state.sampling_active,
        "rate_hz": state.rate_hz,
        "async_aware": state.async_aware,
        "async_mode": state.async_mode,
        "blocker_threshold_ms": state.blocker_threshold_ms,
        "health_url": state.health_url,
        "window_sec": state.window_sec,
        "stats": state.latest_stats,
        "target_managed_pid": state.target_proc.pid if target_running else None,
        "target_url": f"http://127.0.0.1:{state.target_port}" if target_running else None,
    }


@app.post("/api/attach")
async def api_attach(req: AttachRequest) -> dict[str, Any]:
    state.attach(req)
    return {"status": "attached", "pid": req.pid, "rate_hz": req.rate_hz, "async_mode": req.async_mode}


@app.post("/api/detach")
async def api_detach() -> dict[str, Any]:
    state.detach()
    return {"status": "detached"}


@app.post("/api/target/start")
async def api_target_start(auto_attach: bool = True) -> dict[str, Any]:
    pid = state.spawn_target()
    health_url = f"http://127.0.0.1:{state.target_port}/health"
    if auto_attach:
        state.attach(AttachRequest(pid=pid, health_url=health_url))
    return {"pid": pid, "health_url": health_url, "attached": auto_attach}


@app.post("/api/target/stop")
async def api_target_stop() -> dict[str, Any]:
    state.detach()
    state.stop_target()
    return {"status": "stopped"}


@app.post("/api/target/trigger")
async def api_target_trigger(req: TargetTriggerRequest) -> dict[str, Any]:
    base = f"http://127.0.0.1:{state.target_port}"
    action_map: dict[str, tuple[str, str]] = {
        "fast": ("GET", "/api/fast"),
        "rogue-json": ("GET", "/api/rogue-json"),
        "hidden-sleep": ("GET", "/api/hidden-sleep"),
        "cpu-spike": ("GET", "/api/cpu-spike"),
        "leak": ("POST", "/api/leak?mb=4"),
        "leak-reset": ("POST", "/api/leak/reset"),
        "hang": ("POST", "/api/hang?seconds=2.5"),
        "profile-baseline": ("POST", "/api/profile/baseline"),
        "profile-regressed": ("POST", "/api/profile/regressed"),
        "work": ("GET", "/api/work"),
    }
    if req.action not in action_map:
        raise HTTPException(status_code=400, detail=f"Unknown action: {req.action}")

    method, path = action_map[req.action]
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.request(method, f"{base}{path}")
        return {"action": req.action, "status_code": resp.status_code, "body": resp.json()}


@app.get("/api/flamegraph/latest")
async def api_latest_flamegraph() -> dict[str, Any]:
    return {
        "stats": state.latest_stats,
        "tree": state.latest_tree,
        "hotspots": state.latest_hotspots,
        "blockers": list(state.blocker_alerts),
    }


@app.get("/api/snapshots")
async def api_list_snapshots() -> dict[str, Any]:
    items = []
    for path in sorted(SNAPSHOTS_DIR.glob("*.folded"), key=lambda p: p.stat().st_mtime, reverse=True):
        folded = parse_folded_text(path.read_text(encoding="utf-8", errors="replace"))
        items.append(
            {
                "name": path.stem,
                "filename": path.name,
                "total_samples": sum(folded.values()),
                "unique_stacks": len(folded),
                "modified_at": path.stat().st_mtime,
            }
        )
    return {"snapshots": items}


@app.post("/api/snapshots/save")
async def api_save_snapshot(req: SaveSnapshotRequest) -> dict[str, Any]:
    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in req.name).strip("_")
    if not safe_name:
        raise HTTPException(status_code=400, detail="Invalid snapshot name")

    if req.duration_sec and state.attached_pid:
        sampler = TachyonSampler(
            state.attached_pid,
            rate_hz=state.rate_hz,
            async_aware=state.async_aware,
            async_mode=state.async_mode,
        )
        res = await asyncio.to_thread(sampler.sample_duration, req.duration_sec)
        folded = res.folded_stacks
    else:
        folded = state.latest_folded

    if not folded:
        raise HTTPException(status_code=400, detail="No stack samples available yet to save")

    out_path = SNAPSHOTS_DIR / f"{safe_name}.folded"
    out_path.write_text(format_folded_text(folded), encoding="utf-8")
    return {
        "name": safe_name,
        "path": str(out_path),
        "total_samples": sum(folded.values()),
    }


@app.get("/api/diff")
async def api_diff(
    baseline: str = Query(...),
    target: str = Query(...),
) -> dict[str, Any]:
    base_path = SNAPSHOTS_DIR / f"{baseline}.folded"
    target_path = SNAPSHOTS_DIR / f"{target}.folded"
    if not base_path.is_file() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="Baseline or target snapshot not found")

    base_text = base_path.read_text(encoding="utf-8", errors="replace")
    target_text = target_path.read_text(encoding="utf-8", errors="replace")

    diff_tree = compile_differential_tree(base_text, target_text)
    regressions = compute_top_regressions(base_text, target_text, limit=25)
    return {
        "baseline": baseline,
        "target": target,
        "tree": diff_tree,
        "regressions": regressions,
    }


@app.get("/api/hung-dumps")
async def api_hung_dumps() -> dict[str, Any]:
    files = []
    for path in sorted(HUNG_DUMPS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:25]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            files.append(data)
        except Exception:
            continue
    return {"dumps": files}


@app.post("/api/hung-dumps/trigger")
async def api_trigger_hung_dump(reason: str = "manual_snapshot") -> dict[str, Any]:
    if not state.attached_pid:
        raise HTTPException(status_code=400, detail="No target PID attached")
    watchdog = HungProcessWatchdog(
        state.attached_pid,
        state.health_url or f"http://127.0.0.1:{state.target_port}/health",
        output_dir=HUNG_DUMPS_DIR,
    )
    record = await asyncio.to_thread(watchdog.trigger_dump, reason=reason)
    entry = record.to_dict()
    state.hung_dumps.appendleft(entry)
    await state._broadcast({"type": "hung_snapshot", "snapshot": entry})
    return entry


@app.get("/api/dump/{pid}")
async def api_one_shot_dump(pid: int) -> dict[str, Any]:
    if not psutil.pid_exists(pid):
        raise HTTPException(status_code=404, detail=f"PID {pid} not found")
    return await asyncio.to_thread(capture_one_shot_dump, pid, async_aware=True, all_threads=True)


@app.get("/api/export/html", response_class=HTMLResponse)
async def api_export_html(
    baseline: str | None = None,
    target: str | None = None,
) -> HTMLResponse:
    if baseline and target:
        base_path = SNAPSHOTS_DIR / f"{baseline}.folded"
        target_path = SNAPSHOTS_DIR / f"{target}.folded"
        if not base_path.is_file() or not target_path.is_file():
            raise HTTPException(status_code=404, detail="Snapshot not found")
        b_text = base_path.read_text(encoding="utf-8")
        t_text = target_path.read_text(encoding="utf-8")
        tree = compile_differential_tree(b_text, t_text)
        hotspots = compute_function_stats(parse_folded_text(t_text), limit=25)
        regressions = compute_top_regressions(b_text, t_text, limit=25)
        title = f"TachyonPulse Differential Report ({baseline} vs {target})"
    else:
        tree = state.latest_tree
        hotspots = state.latest_hotspots
        regressions = []
        title = f"TachyonPulse Live Performance Report (PID {state.attached_pid or 'N/A'})"

    html_doc = export_html_report(
        title=title,
        tree=tree,
        hotspots=hotspots,
        blockers=list(state.blocker_alerts),
        regressions=regressions,
        metadata=state.latest_stats,
    )
    return HTMLResponse(
        content=html_doc,
        headers={"Content-Disposition": 'attachment; filename="tachyonpulse-report.html"'},
    )


@app.websocket("/ws/stream")
async def ws_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    state.clients.add(websocket)
    try:
        # Send immediate bootstrap snapshot
        await websocket.send_text(
            json.dumps(
                {
                    "type": "flamegraph_update",
                    "stats": state.latest_stats,
                    "tree": state.latest_tree,
                    "hotspots": state.latest_hotspots,
                    "recent_blockers": list(state.blocker_alerts)[:20],
                }
            )
        )
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        state.clients.discard(websocket)
    except Exception:
        state.clients.discard(websocket)


@app.get("/")
async def root_info() -> dict[str, Any]:
    return {
        "service": "TachyonPulse Backend API",
        "version": "0.1.0",
        "docs": "/docs",
        "websocket": "/ws/stream",
        "endpoints": [
            "GET /api/status",
            "POST /api/attach",
            "POST /api/detach",
            "POST /api/target/start",
            "POST /api/target/stop",
            "POST /api/target/trigger",
            "GET /api/flamegraph/latest",
            "GET /api/snapshots",
            "POST /api/snapshots/save",
            "GET /api/diff",
            "GET /api/hung-dumps",
            "POST /api/hung-dumps/trigger",
            "GET /api/dump/{pid}",
            "GET /api/export/html",
        ],
    }
