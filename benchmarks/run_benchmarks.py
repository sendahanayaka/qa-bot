"""Reproducible benchmark suite for QA Bot Phase 10.

Measures actual execution time, memory overhead (tracemalloc), success rate,
and throughput across core QA Bot subsystems using deterministic local fixtures.

Run:
    python benchmarks/run_benchmarks.py
"""

from __future__ import annotations

import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from typing import Any, Callable, Dict, List

from PIL import Image, ImageDraw

from qa_bot.ai.models import TargetSpec
from qa_bot.core.models import RunRecord, StepRecord
from qa_bot.core.status import RunStatus, StepStatus, VerificationStatus
from qa_bot.history.db import HistoryStore
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.generators import generate_html_report, generate_json_report
from qa_bot.reporting.sanitizer import sanitize_dict, sanitize_text
from qa_bot.reporting.visual import compare_screenshots, save_baseline
from qa_bot.workflows.models import WorkflowDefinition, WorkflowStep
from qa_bot.workflows.store import WorkflowStore


def _bench(name: str, iterations: int, fn: Callable[[], bool]) -> Dict[str, Any]:
    """Run a benchmark callable N times and collect timing, success, and peak memory."""
    durations_ms: List[float] = []
    successes = 0
    tracemalloc.start()
    try:
        for _ in range(iterations):
            t0 = time.perf_counter()
            ok = fn()
            dt = (time.perf_counter() - t0) * 1000.0
            durations_ms.append(dt)
            if ok:
                successes += 1
        _current, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    return {
        "benchmark": name,
        "iterations": iterations,
        "successes": successes,
        "success_rate_pct": round((successes / iterations) * 100.0, 2) if iterations else 0.0,
        "total_ms": round(sum(durations_ms), 2),
        "avg_ms": round(statistics.mean(durations_ms), 3) if durations_ms else 0.0,
        "p95_ms": round(sorted(durations_ms)[max(0, int(0.95 * len(durations_ms)) - 1)], 3),
        "peak_mem_kb": round(peak_bytes / 1024.0, 2),
    }


def main() -> int:
    results: List[Dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="qa_bot_bench_", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        paths = AppPaths(base_dir=root / "data", config_dir=root / "cfg")
        paths.ensure_directories()

        # 1. Visual Regression Diff (1280x720 PNG)
        base_raw = root / "base_raw.png"
        curr_raw = root / "curr_raw.png"
        img_a = Image.new("RGBA", (1280, 720), (245, 248, 250, 255))
        img_a.save(base_raw, format="PNG")
        img_b = img_a.copy()
        draw = ImageDraw.Draw(img_b)
        draw.rectangle([100, 100, 300, 220], fill=(220, 38, 38, 255))
        img_b.save(curr_raw, format="PNG")
        baseline = save_baseline(base_raw, root / "baseline_720p.png")

        def _run_visual_diff() -> bool:
            res = compare_screenshots(
                baseline,
                curr_raw,
                diff_output_path=root / "diff_720p.png",
                threshold_percentage=5.0,
            )
            return res.passed and res.changed_pixels > 0

        results.append(_bench("visual_diff_1280x720", 10, _run_visual_diff))

        # 2. Report Generation (HTML + JSON with 50 steps)
        run_id = "bench_run_01"
        run_dir = paths.get_run_dir(run_id, create=True)
        steps = [
            StepRecord(
                run_id=run_id,
                step_id=f"step_{i:03d}",
                action="click" if i % 2 == 0 else "type",
                target=f"#btn-{i}",
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
                duration_ms=42.5,
                verification_evidence="DOM updated",
            )
            for i in range(1, 51)
        ]
        record = RunRecord(run_id=run_id, status=RunStatus.COMPLETED, steps=steps)

        def _run_report_gen() -> bool:
            html_p = generate_html_report(record, run_dir, paths.get_run_report_html_path(run_id))
            json_p = generate_json_report(record, paths.get_run_report_json_path(run_id))
            return html_p.is_file() and json_p.is_file()

        results.append(_bench("report_gen_50_steps_html_json", 20, _run_report_gen))

        # 3. SQLite History Persistence + Query
        store = HistoryStore(paths.history_db_path)
        store.initialize()

        def _run_history_ops() -> bool:
            rid = f"hist_{time.perf_counter_ns()}"
            rec = RunRecord(
                run_id=rid,
                status=RunStatus.COMPLETED,
                steps=[s.model_copy(update={"run_id": rid}) for s in steps[:10]],
            )
            store.save_run(rec)
            fetched = store.get_run(rid)
            return fetched is not None and fetched.get("run", {}).get("run_id") == rid

        results.append(_bench("sqlite_history_save_and_get", 25, _run_history_ops))

        # 4. Workflow Save + Load + Validation
        wf_store = WorkflowStore(paths.workflows_dir)
        wf = WorkflowDefinition(
            workflow_id="bench_login_flow",
            name="bench_login_flow",
            description="Benchmark workflow",
            steps=[
                WorkflowStep(step_index=1, action="navigate", url="https://example.com/login"),
                WorkflowStep(step_index=2, action="type", browser_target=TargetSpec(selector="#user"), input_text="alice"),
                WorkflowStep(step_index=3, action="click", browser_target=TargetSpec(selector="#submit")),
            ],
        )

        def _run_workflow_roundtrip() -> bool:
            wf_store.save(wf)
            loaded = wf_store.load("bench_login_flow")
            return loaded is not None and len(loaded.steps) == 3

        results.append(_bench("workflow_save_load_roundtrip", 25, _run_workflow_roundtrip))

        # 5. Secret Redaction & Sanitization
        sample_payload = {
            "token": "sk-or-v1-1234567890abcdef1234567890abcdef",
            "auth": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig",
            "note": "Normal log line with api_key=super_secret_value_999",
        }

        def _run_sanitizer() -> bool:
            cleaned = sanitize_dict(sample_payload)
            txt = sanitize_text(sample_payload["note"])
            return "1234567890abcdef" not in json.dumps(cleaned) and "super_secret_value_999" not in txt

        results.append(_bench("secret_sanitization_dict_and_text", 100, _run_sanitizer))

    output = {
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "benchmarks": results,
    }
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
