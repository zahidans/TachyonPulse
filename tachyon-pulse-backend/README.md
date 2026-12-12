# TachyonPulse Backend (Pure Python 3.15 + Rust Compiler)

Standalone backend-only distribution of **TachyonPulse** — Zero-Overhead Production Async & Thread Profiler without any React/Node frontend dependencies.

## Structure
- `tachyon_pulse/sampler.py` — External Python 3.15 Tachyon (`profiling.sampling`) PID sampler & blocker streak detector
- `tachyon_pulse/async_walker.py` — `--async-aware` coroutine await-chain & OS thread stack reconstructor
- `tachyon_pulse/blocker_detector.py` — PEP 669 (`sys.monitoring`) event-loop stall detector (`> 20ms`)
- `tachyon_pulse/compiler.py` — Folded stack aggregator, Commit A vs. Commit B diff engine, and HTML report generator
- `tachyon_pulse/watchdog.py` — Automated `/health` timeout watchdog for one-shot hung-process dumps
- `tachyon_pulse/server.py` — FastAPI REST + WebSocket (`/ws/stream`) APM backend & Swagger UI (`/docs`)
- `tachyon_pulse/cli.py` — CLI (`attach`, `dump`, `diff`, `watchdog`, `serve`)
- `rust_compiler/` — Native Rust differential flamegraph compiler crate
- `target_app/app.py` — Target FastAPI workload simulator for testing/benchmarking
- `scripts/run_audit.py` — Overhead audit, blocker detection check, and differential snapshot generator
- `tests/test_tachyon_pulse.py` — Pytest backend test suite

## Run Commands
```powershell
Set-Location C:\Users\SAI\.gemini\antigravity\scratch\tachyon-pulse-backend

# 1. Start the backend APM API + WebSocket server (Swagger UI at http://127.0.0.1:8000/docs)
C:\Users\SAI\AppData\Local\Python\pythoncore-3.15-64\python.exe -m tachyon_pulse serve --spawn-target --port 8000

# 2. Attach externally to any live Python 3.15 PID
C:\Users\SAI\AppData\Local\Python\pythoncore-3.15-64\python.exe -m tachyon_pulse attach <PID> -d 5 --async-aware -o snapshots\live.folded --html report.html

# 3. One-shot thread + coroutine dump
C:\Users\SAI\AppData\Local\Python\pythoncore-3.15-64\python.exe -m tachyon_pulse dump <PID> --async-aware

# 4. Run backend tests & audit
C:\Users\SAI\AppData\Local\Python\pythoncore-3.15-64\python.exe -m pytest -v
C:\Users\SAI\AppData\Local\Python\pythoncore-3.15-64\python.exe scripts\run_audit.py
```
