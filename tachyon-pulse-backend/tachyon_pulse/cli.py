"""TachyonPulse CLI wrapper around Python 3.15 Tachyon (`profiling.sampling`)."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import click
import uvicorn

from .compiler import (
    compile_differential_tree,
    compile_flamegraph_tree,
    compute_function_stats,
    compute_top_regressions,
    export_html_report,
    parse_folded_text,
)
from .sampler import TachyonSampler, capture_one_shot_dump
from .watchdog import HungProcessWatchdog, format_dump_text


@click.group(help="TachyonPulse: Zero-Overhead Python 3.15 Async & Thread Profiler.")
def main() -> None:
    pass


@main.command("attach")
@click.argument("pid", type=int)
@click.option("-d", "--duration", default=5.0, show_default=True, help="Sampling duration in seconds.")
@click.option("-r", "--rate", "rate_hz", default=500, show_default=True, help="Sampling frequency in Hz.")
@click.option("--async-aware/--no-async-aware", default=True, show_default=True, help="Enable async-aware coroutine stack reconstruction.")
@click.option(
    "--async-mode",
    type=click.Choice(["hybrid", "running", "all", "threads"]),
    default="hybrid",
    show_default=True,
    help="Stack walking mode.",
)
@click.option("--mode", type=click.Choice(["wall", "cpu", "gil", "exception", "all"]), default="wall", show_default=True)
@click.option("--blocker-ms", default=20.0, show_default=True, help="Event-loop blocker threshold in ms.")
@click.option("-o", "--output", type=click.Path(), default=None, help="Output folded stack file path.")
@click.option("--json-tree", type=click.Path(), default=None, help="Optional compiled D3-Flamegraph JSON output.")
@click.option("--html", "html_out", type=click.Path(), default=None, help="Optional standalone HTML report output.")
def attach_cmd(
    pid: int,
    duration: float,
    rate_hz: int,
    async_aware: bool,
    async_mode: str,
    mode: str,
    blocker_ms: float,
    output: str | None,
    json_tree: str | None,
    html_out: str | None,
) -> None:
    """Attach externally to a running Python 3.15 PID and capture stacks."""
    sampler = TachyonSampler(
        pid,
        rate_hz=rate_hz,
        all_threads=True,
        async_aware=async_aware,
        async_mode=async_mode,
        mode=mode,
        blocker_threshold_ms=blocker_ms,
    )
    click.echo(f"Attaching TachyonPulse to PID {sampler.pid} at {rate_hz} Hz ({sampler.async_mode}) for {duration}s...")
    result = sampler.sample_duration(duration_sec=duration)

    click.echo(
        f"Captured {result.total_samples} samples ({result.sample_rate_hz:.1f} Hz), "
        f"{len(result.folded_stacks)} unique stacks, {len(result.blocker_alerts)} event-loop blocker alerts."
    )

    hotspots = compute_function_stats(result.folded_stacks, limit=10)
    if hotspots:
        click.echo("\nTop Hotspots:")
        for row in hotspots:
            click.echo(f"  {row['inclusive_pct']:6.2f}% incl | {row['self_pct']:6.2f}% self | {row['frame']}")

    if result.blocker_alerts:
        click.echo("\nEvent-Loop Blocker Alerts:")
        for alert in result.blocker_alerts[:10]:
            click.echo(
                f"  [BLOCKER {alert.duration_ms:.1f}ms] {alert.blocking_function} "
                f"in {alert.task_name or 'main_thread'} ({os.path.basename(alert.filename)}:{alert.lineno})"
            )

    if output:
        result.write_folded(output)
        click.echo(f"Saved folded stacks to {output}")

    tree = compile_flamegraph_tree(result.folded_stacks)
    if json_tree:
        Path(json_tree).write_text(json.dumps(tree, indent=2), encoding="utf-8")
        click.echo(f"Saved flamegraph JSON to {json_tree}")

    if html_out:
        html_doc = export_html_report(
            title=f"TachyonPulse Profile (PID {sampler.pid})",
            tree=tree,
            hotspots=hotspots,
            blockers=[a.to_dict() for a in result.blocker_alerts],
            metadata=result.to_dict(),
        )
        Path(html_out).write_text(html_doc, encoding="utf-8")
        click.echo(f"Saved HTML report to {html_out}")


@main.command("dump")
@click.argument("pid", type=int)
@click.option("--async-aware/--no-async-aware", default=True, show_default=True)
@click.option("--json", "as_json", is_flag=True, default=False)
def dump_cmd(pid: int, async_aware: bool, as_json: bool) -> None:
    """One-shot thread and coroutine await-chain dump for a live PID."""
    dump = capture_one_shot_dump(pid, async_aware=async_aware, all_threads=True)
    if as_json:
        click.echo(json.dumps(dump, indent=2))
    else:
        click.echo(format_dump_text(dump, reason="cli_dump"))


@main.command("diff")
@click.argument("baseline", type=click.Path(exists=True))
@click.argument("target", type=click.Path(exists=True))
@click.option("-o", "--output", type=click.Path(), default=None, help="Output differential JSON path.")
@click.option("--html", "html_out", type=click.Path(), default=None, help="Output differential HTML report path.")
def diff_cmd(baseline: str, target: str, output: str | None, html_out: str | None) -> None:
    """Compute differential flamegraph & CPU regressions between two folded profiles."""
    base_text = Path(baseline).read_text(encoding="utf-8", errors="replace")
    target_text = Path(target).read_text(encoding="utf-8", errors="replace")

    tree = compile_differential_tree(base_text, target_text)
    regressions = compute_top_regressions(base_text, target_text, limit=20)
    hotspots = compute_function_stats(parse_folded_text(target_text), limit=20)

    click.echo(f"Differential Analysis: {baseline} -> {target}")
    for r in regressions[:15]:
        sign = "+" if r["delta_pct"] > 0 else ""
        click.echo(f"  {sign}{r['delta_pct']:6.2f}% ({r['baseline_pct']:.2f}% -> {r['target_pct']:.2f}%) | {r['frame']}")

    if output:
        Path(output).write_text(json.dumps({"tree": tree, "regressions": regressions}, indent=2), encoding="utf-8")
        click.echo(f"Saved diff JSON to {output}")

    if html_out:
        html_doc = export_html_report(
            title=f"TachyonPulse Differential Report ({Path(baseline).name} vs {Path(target).name})",
            tree=tree,
            hotspots=hotspots,
            regressions=regressions,
        )
        Path(html_out).write_text(html_doc, encoding="utf-8")
        click.echo(f"Saved differential HTML report to {html_out}")


@main.command("watchdog")
@click.argument("pid", type=int)
@click.argument("health_url")
@click.option("--timeout", default=1.0, show_default=True)
@click.option("--interval", default=1.5, show_default=True)
@click.option("--out-dir", default="snapshots/hung_dumps", show_default=True)
def watchdog_cmd(pid: int, health_url: str, timeout: float, interval: float, out_dir: str) -> None:
    """Monitor health_url and automatically dump stacks on timeout."""
    wd = HungProcessWatchdog(pid, health_url, output_dir=out_dir, timeout_sec=timeout, poll_interval_sec=interval)
    click.echo(f"Watching PID {pid} via {health_url} (timeout={timeout}s)...")
    try:
        while True:
            rec = wd.check_once()
            if rec is not None:
                click.echo(f"[HUNG SNAPSHOT] {rec.reason} -> {rec.text_path}")
            time.sleep(interval)
    except KeyboardInterrupt:
        click.echo("Watchdog stopped.")


@main.command("serve")
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8000, show_default=True, type=int)
@click.option("--pid", default=None, type=int, help="Target Python PID to attach automatically.")
@click.option("--health-url", default=None, help="Optional target health check URL for watchdog.")
@click.option("--spawn-target", is_flag=True, default=False, help="Spawn built-in target workload simulator on port 8001.")
def serve_cmd(host: str, port: int, pid: int | None, health_url: str | None, spawn_target: bool) -> None:
    """Start the TachyonPulse Live APM backend & WebSocket server."""
    if pid is not None:
        os.environ["TACHYON_ATTACH_PID"] = str(pid)
    if health_url:
        os.environ["TACHYON_HEALTH_URL"] = health_url
    if spawn_target:
        os.environ["TACHYON_SPAWN_TARGET"] = "1"
    uvicorn.run("tachyon_pulse.server:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
