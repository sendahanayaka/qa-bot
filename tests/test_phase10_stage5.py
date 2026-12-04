"""Unit tests for Phase 10 Stage 5: Visual Regression Testing."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner
from PIL import Image, ImageDraw

from qa_bot.cli.main import cli
from qa_bot.core.models import RunRecord
from qa_bot.core.status import RunStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.generators import generate_html_report
from qa_bot.reporting.visual import compare_screenshots, save_baseline


def _make_png(path: Path, size: tuple[int, int] = (100, 100), box_color: tuple[int, int, int, int] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", size, (255, 255, 255, 255))
    if box_color is not None:
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 10, 49, 49], fill=box_color)  # 40x40 = 1600 pixels (16% of 100x100)
    img.save(path, format="PNG")
    return path


def test_visual_diff_identical_changed_and_viewport_mismatch(tmp_path: Path) -> None:
    base_src = _make_png(tmp_path / "raw_base.png", size=(100, 100))
    baseline = save_baseline(base_src, tmp_path / "baselines" / "home.png")
    assert baseline.is_file()

    # Identical image
    same = _make_png(tmp_path / "same.png", size=(100, 100))
    res_same = compare_screenshots(baseline, same, threshold_percentage=1.0)
    assert res_same.passed is True
    assert res_same.diff_percentage == 0.0
    assert res_same.changed_pixels == 0

    # Changed image (16% changed -> fails 1% threshold, passes 20% threshold)
    changed = _make_png(tmp_path / "changed.png", size=(100, 100), box_color=(0, 0, 0, 255))
    diff_out = tmp_path / "diffs" / "diff.png"
    res_fail = compare_screenshots(baseline, changed, diff_output_path=diff_out, threshold_percentage=1.0)
    assert res_fail.passed is False
    assert res_fail.changed_pixels == 1600
    assert res_fail.diff_percentage == 16.0
    assert diff_out.is_file()
    assert "does not determine functional correctness" in res_fail.notes

    res_pass_high = compare_screenshots(baseline, changed, threshold_percentage=20.0)
    assert res_pass_high.passed is True

    # Viewport size mismatch
    resized = _make_png(tmp_path / "resized.png", size=(120, 100))
    res_size = compare_screenshots(baseline, resized, diff_output_path=tmp_path / "diffs" / "size_diff.png")
    assert res_size.size_mismatch is True
    assert res_size.passed is False


def test_html_report_renders_downloads_and_visual_regression(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    run_id = "run-vis-1"
    run_dir = paths.get_run_dir(run_id, create=True)
    b_img = _make_png(run_dir / "screenshots" / "base.png")
    c_img = _make_png(run_dir / "screenshots" / "curr.png", box_color=(255, 0, 0, 255))
    d_img = run_dir / "screenshots" / "diff.png"
    diff_res = compare_screenshots(b_img, c_img, diff_output_path=d_img, threshold_percentage=1.0)

    record = RunRecord(
        run_id=run_id,
        status=RunStatus.COMPLETED,
        downloads=[
            {
                "guid": "dl-1",
                "url": "https://example.com/file.txt",
                "final_filename": "file.txt",
                "status": "completed",
                "received_bytes": 128,
                "total_bytes": 128,
                "file_path": str(run_dir / "downloads" / "file.txt"),
            }
        ],
        visual_diffs=[diff_res.model_dump()],
    )
    out_html = paths.get_run_report_html_path(run_id)
    generate_html_report(record, run_dir, out_html)
    html_text = out_html.read_text(encoding="utf-8")
    assert "Browser Downloads (1)" in html_text
    assert "file.txt" in html_text
    assert "Visual Regression Diffs (Pixel Appearance Only)" in html_text
    assert "16.0%" in html_text
    assert "Diff PNG" in html_text


def test_cli_reports_baseline_and_visual_diff(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    run_id = "run-cli-vis"
    shots_dir = paths.get_run_screenshots_dir(run_id, create=True)
    _make_png(shots_dir / "shot_01.png")
    paths.get_run_json_path(run_id).write_text(json.dumps({"run_id": run_id, "status": "completed"}), encoding="utf-8")

    runner = CliRunner()
    res1 = runner.invoke(cli, ["--data-dir", str(tmp_path), "reports", "baseline", run_id, "--name", "homepage"])
    assert res1.exit_code == 0, res1.output
    assert (tmp_path / "baselines" / "homepage.png").is_file()

    # Same run screenshot vs baseline -> PASS
    res2 = runner.invoke(
        cli, ["--data-dir", str(tmp_path), "reports", "visual-diff", "homepage", run_id, "--json-out", "--fail-on-diff"]
    )
    assert res2.exit_code == 0, res2.output
    payload = json.loads(res2.output)
    assert payload["passed"] is True
    assert payload["diff_percentage"] == 0.0

    # Changed screenshot vs baseline -> FAIL with --fail-on-diff
    changed = _make_png(tmp_path / "changed_cli.png", box_color=(10, 20, 30, 255))
    res3 = runner.invoke(
        cli, ["--data-dir", str(tmp_path), "reports", "visual-diff", "homepage", str(changed), "--fail-on-diff"]
    )
    assert res3.exit_code != 0
    assert "FAIL" in res3.output
