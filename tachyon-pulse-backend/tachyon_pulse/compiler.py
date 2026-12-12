"""Differential Flamegraph Compiler (Python engine + Rust binary integration).

Aggregates folded stack samples into hierarchical D3-Flamegraph JSON trees,
computes normalized before/after differential regressions (Commit A vs Commit B),
and exports standalone HTML performance reports.
"""

from __future__ import annotations

import html
import json
import os
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any


_RUST_BIN_CANDIDATES = (
    Path(__file__).resolve().parent.parent / "rust_compiler" / "target" / "release" / "tachyon-diff-compiler.exe",
    Path(__file__).resolve().parent.parent / "rust_compiler" / "target" / "release" / "tachyon-diff-compiler",
)


def find_rust_compiler() -> Path | None:
    for candidate in _RUST_BIN_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def parse_folded_text(folded_text: str) -> dict[str, int]:
    """Parse folded stack format (`frame1;frame2;frame3 count`) into counts."""
    counts: Counter[str] = Counter()
    for raw in folded_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " " not in line:
            continue
        stack, count_str = line.rsplit(" ", 1)
        try:
            count = int(count_str.strip())
        except ValueError:
            continue
        if count > 0 and stack:
            counts[stack] += count
    return dict(counts)


def format_folded_text(folded_stacks: dict[str, int]) -> str:
    lines = sorted(folded_stacks.items(), key=lambda kv: (-kv[1], kv[0]))
    return "".join(f"{stack} {count}\n" for stack, count in lines if count > 0)


def _new_node(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "value": 0,
        "baseline_value": 0,
        "delta": 0,
        "delta_pct": 0.0,
        "_children": {},
    }


def _insert_stack(
    root: dict[str, Any],
    frames: list[str],
    target_count: int,
    baseline_count: int,
) -> None:
    node = root
    node["value"] += target_count
    node["baseline_value"] += baseline_count
    for frame in frames:
        children = node["_children"]
        child = children.get(frame)
        if child is None:
            child = _new_node(frame)
            children[frame] = child
        node = child
        node["value"] += target_count
        node["baseline_value"] += baseline_count


def _finalize_node(node: dict[str, Any]) -> dict[str, Any]:
    val = node["value"]
    base = node["baseline_value"]
    delta = val - base
    if base == 0:
        delta_pct = 100.0 if val > 0 else 0.0
    else:
        delta_pct = round((delta / base) * 100.0, 2)

    children_map = node.pop("_children")
    children = [_finalize_node(c) for c in children_map.values()]
    children.sort(key=lambda c: (-c["value"], c["name"]))

    # d3-flame-graph displays `value` as total width.
    # For removed functions (val == 0, base > 0) in diff mode, keep a minimal 1-unit
    # display value only if needed, or preserve exact counts in `value`/`baseline_value`.
    return {
        "name": node["name"],
        "value": val,
        "baseline_value": base,
        "delta": delta,
        "delta_pct": delta_pct,
        "children": children,
    }


def compile_flamegraph_tree(
    folded_stacks: dict[str, int] | str,
    *,
    use_rust_if_available: bool = True,
) -> dict[str, Any]:
    """Compile folded stacks into a D3-Flamegraph compatible tree JSON."""
    if isinstance(folded_stacks, str):
        counts = parse_folded_text(folded_stacks)
        raw_text = folded_stacks
    else:
        counts = folded_stacks
        raw_text = None

    rust_bin = find_rust_compiler() if use_rust_if_available else None
    if rust_bin is not None:
        if raw_text is None:
            raw_text = format_folded_text(counts)
        with tempfile.NamedTemporaryFile("w", suffix=".folded", delete=False, encoding="utf-8") as tmp:
            tmp.write(raw_text)
            tmp_path = tmp.name
        try:
            proc = subprocess.run(
                [str(rust_bin), "compile", tmp_path],
                capture_output=True,
                text=True,
                check=True,
            )
            return json.loads(proc.stdout)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    root = _new_node("root")
    for stack, count in counts.items():
        if count <= 0:
            continue
        frames = [f for f in stack.split(";") if f]
        _insert_stack(root, frames, count, count)
    return _finalize_node(root)


def compile_differential_tree(
    baseline_stacks: dict[str, int] | str,
    target_stacks: dict[str, int] | str,
    *,
    normalize_totals: bool = True,
    use_rust_if_available: bool = True,
) -> dict[str, Any]:
    """Compute differential flamegraph tree comparing baseline (A) vs target (B)."""
    base_counts = parse_folded_text(baseline_stacks) if isinstance(baseline_stacks, str) else baseline_stacks
    target_counts = parse_folded_text(target_stacks) if isinstance(target_stacks, str) else target_stacks

    rust_bin = find_rust_compiler() if (use_rust_if_available and normalize_totals) else None
    if rust_bin is not None:
        with (
            tempfile.NamedTemporaryFile("w", suffix=".folded", delete=False, encoding="utf-8") as bf,
            tempfile.NamedTemporaryFile("w", suffix=".folded", delete=False, encoding="utf-8") as tf,
        ):
            bf.write(format_folded_text(base_counts))
            tf.write(format_folded_text(target_counts))
            b_path, t_path = bf.name, tf.name
        try:
            proc = subprocess.run(
                [str(rust_bin), "diff", b_path, t_path],
                capture_output=True,
                text=True,
                check=True,
            )
            return json.loads(proc.stdout)
        finally:
            for p in (b_path, t_path):
                try:
                    os.unlink(p)
                except OSError:
                    pass

    base_total = sum(v for v in base_counts.values() if v > 0)
    target_total = sum(v for v in target_counts.values() if v > 0)
    scale = (target_total / base_total) if (normalize_totals and base_total > 0 and target_total > 0) else 1.0

    merged: dict[str, list[int]] = {}
    for stack, count in base_counts.items():
        if count <= 0:
            continue
        scaled = int(round(count * scale))
        merged.setdefault(stack, [0, 0])[1] += scaled
    for stack, count in target_counts.items():
        if count <= 0:
            continue
        merged.setdefault(stack, [0, 0])[0] += count

    root = _new_node("root")
    for stack, (t_cnt, b_cnt) in merged.items():
        frames = [f for f in stack.split(";") if f]
        _insert_stack(root, frames, t_cnt, b_cnt)
    return _finalize_node(root)


def compute_function_stats(folded_stacks: dict[str, int], *, limit: int = 25) -> list[dict[str, Any]]:
    """Aggregate self-time and inclusive-time sample counts per frame token."""
    total = sum(v for v in folded_stacks.values() if v > 0)
    if total == 0:
        return []

    self_counts: Counter[str] = Counter()
    inclusive_counts: Counter[str] = Counter()

    for stack, count in folded_stacks.items():
        if count <= 0:
            continue
        frames = [f for f in stack.split(";") if f]
        if not frames:
            continue
        self_counts[frames[-1]] += count
        for unique_frame in set(frames):
            inclusive_counts[unique_frame] += count

    rows: list[dict[str, Any]] = []
    for frame, incl in inclusive_counts.most_common(limit):
        self_cnt = self_counts.get(frame, 0)
        rows.append(
            {
                "frame": frame,
                "inclusive_samples": incl,
                "inclusive_pct": round((incl / total) * 100.0, 2),
                "self_samples": self_cnt,
                "self_pct": round((self_cnt / total) * 100.0, 2),
            }
        )
    return rows


def compute_top_regressions(
    baseline_stacks: dict[str, int] | str,
    target_stacks: dict[str, int] | str,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return functions sorted by biggest positive or negative percentage regression."""
    base_counts = parse_folded_text(baseline_stacks) if isinstance(baseline_stacks, str) else baseline_stacks
    target_counts = parse_folded_text(target_stacks) if isinstance(target_stacks, str) else target_stacks

    base_total = sum(v for v in base_counts.values() if v > 0) or 1
    target_total = sum(v for v in target_counts.values() if v > 0) or 1

    def _agg_pct(counts: dict[str, int], total: int) -> tuple[dict[str, float], dict[str, float]]:
        incl: Counter[str] = Counter()
        self_c: Counter[str] = Counter()
        for stack, cnt in counts.items():
            if cnt <= 0:
                continue
            frames = [f for f in stack.split(";") if f]
            if not frames:
                continue
            self_c[frames[-1]] += cnt
            for uf in set(frames):
                incl[uf] += cnt
        return (
            {k: (v / total) * 100.0 for k, v in incl.items()},
            {k: (v / total) * 100.0 for k, v in self_c.items()},
        )

    base_incl, base_self = _agg_pct(base_counts, base_total)
    target_incl, target_self = _agg_pct(target_counts, target_total)

    all_frames = set(base_incl) | set(target_incl)
    regressions: list[dict[str, Any]] = []
    for frame in all_frames:
        # Skip thread/task root prefix tokens so real code functions surface
        if frame.startswith(("tid:", "thread:")):
            continue
        b_i = base_incl.get(frame, 0.0)
        t_i = target_incl.get(frame, 0.0)
        b_s = base_self.get(frame, 0.0)
        t_s = target_self.get(frame, 0.0)
        delta_incl = t_i - b_i
        delta_self = t_s - b_s
        if abs(delta_incl) < 0.1 and abs(delta_self) < 0.1:
            continue
        regressions.append(
            {
                "frame": frame,
                "baseline_pct": round(b_i, 2),
                "target_pct": round(t_i, 2),
                "delta_pct": round(delta_incl, 2),
                "baseline_self_pct": round(b_s, 2),
                "target_self_pct": round(t_s, 2),
                "delta_self_pct": round(delta_self, 2),
                "status": "regressed" if delta_incl > 0 else "improved",
            }
        )

    regressions.sort(key=lambda r: (-r["delta_pct"], -abs(r["delta_self_pct"])))
    return regressions[:limit]


def export_html_report(
    *,
    title: str,
    tree: dict[str, Any],
    hotspots: list[dict[str, Any]],
    blockers: list[dict[str, Any]] | None = None,
    regressions: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
) -> str:
    """Generate a standalone, self-contained HTML performance report."""
    blockers = blockers or []
    regressions = regressions or []
    metadata = metadata or {}
    generated_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())

    hotspot_rows = "\n".join(
        f"<tr><td><code>{html.escape(r['frame'])}</code></td>"
        f"<td>{r['inclusive_samples']}</td><td>{r['inclusive_pct']}%</td>"
        f"<td>{r['self_samples']}</td><td>{r['self_pct']}%</td></tr>"
        for r in hotspots
    )

    blocker_rows = "\n".join(
        f"<tr><td>{html.escape(str(b.get('blocking_function') or b.get('blocking_callable', '')))}</td>"
        f"<td><code>{html.escape(str(b.get('task_name') or b.get('coroutine_name', '')))}</code></td>"
        f"<td><strong>{b.get('duration_ms', 0)} ms</strong></td>"
        f"<td><code>{html.escape(' -> '.join(b.get('stack_trace') or b.get('call_stack') or []))}</code></td></tr>"
        for b in blockers
    )

    regression_rows = "\n".join(
        f"<tr class='{'reg' if r['delta_pct'] > 0 else 'imp'}'>"
        f"<td><code>{html.escape(r['frame'])}</code></td>"
        f"<td>{r['baseline_pct']}%</td><td>{r['target_pct']}%</td>"
        f"<td>{'+' if r['delta_pct'] > 0 else ''}{r['delta_pct']}%</td></tr>"
        for r in regressions
    )

    tree_json = json.dumps(tree)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: #0b1020; color: #e2e8f0; margin: 0; padding: 24px; }}
  h1, h2 {{ margin: 0 0 12px; }}
  .meta {{ color: #94a3b8; font-size: 13px; margin-bottom: 24px; }}
  .card {{ background: #121933; border: 1px solid #263159; border-radius: 10px; padding: 18px; margin-bottom: 20px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #1e294b; vertical-align: top; }}
  th {{ color: #93c5fd; font-weight: 600; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; color: #f8fafc; word-break: break-word; }}
  .reg td:last-child {{ color: #f87171; font-weight: 700; }}
  .imp td:last-child {{ color: #34d399; font-weight: 700; }}
  input {{ background: #0b1020; border: 1px solid #334155; color: #f8fafc; padding: 8px 12px; border-radius: 6px; width: 320px; margin-bottom: 12px; }}
  .bar-row {{ display: flex; align-items: center; gap: 10px; margin: 4px 0; font-size: 12px; }}
  .bar {{ height: 18px; border-radius: 4px; background: linear-gradient(90deg, #f97316, #ef4444); min-width: 2px; }}
</style>
</head>
<body>
  <h1>{html.escape(title)}</h1>
  <div class="meta">Generated: {html.escape(generated_at)} | Total Samples: {tree.get('value', 0)} | Metadata: {html.escape(json.dumps(metadata))}</div>

  <div class="card">
    <h2>Top Hotspots</h2>
    <input id="filterInput" type="text" placeholder="Filter frames..." oninput="filterRows()" />
    <table id="hotspotTable">
      <thead><tr><th>Frame</th><th>Inclusive</th><th>Inclusive %</th><th>Self</th><th>Self %</th></tr></thead>
      <tbody>{hotspot_rows or '<tr><td colspan="5">No samples collected.</td></tr>'}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Event-Loop Blocker Alerts (&gt;20ms)</h2>
    <table>
      <thead><tr><th>Blocking Call</th><th>Coroutine / Task</th><th>Duration</th><th>Call Chain</th></tr></thead>
      <tbody>{blocker_rows or '<tr><td colspan="4">No blockers detected.</td></tr>'}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Differential Regressions</h2>
    <table>
      <thead><tr><th>Frame</th><th>Baseline %</th><th>Target %</th><th>Delta</th></tr></thead>
      <tbody>{regression_rows or '<tr><td colspan="4">No differential comparison attached.</td></tr>'}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Interactive Call Tree Preview</h2>
    <div id="treeSummary"></div>
  </div>

  <script>
    const FLAME_TREE = {tree_json};
    function filterRows() {{
      const q = document.getElementById('filterInput').value.toLowerCase();
      document.querySelectorAll('#hotspotTable tbody tr').forEach(tr => {{
        tr.style.display = tr.innerText.toLowerCase().includes(q) ? '' : 'none';
      }});
    }}
    (function renderSummary() {{
      const el = document.getElementById('treeSummary');
      const total = Math.max(FLAME_TREE.value || 1, 1);
      const children = (FLAME_TREE.children || []).slice(0, 12);
      el.innerHTML = children.map(c => {{
        const pct = ((c.value / total) * 100).toFixed(1);
        return `<div class="bar-row"><div style="width:260px;overflow:hidden;text-overflow:ellipsis;"><code>${{c.name}}</code></div><div class="bar" style="width:${{Math.max(pct * 3, 2)}}px"></div><span>${{c.value}} (${{pct}}%)</span></div>`;
      }}).join('');
    }})();
  </script>
</body>
</html>
"""
