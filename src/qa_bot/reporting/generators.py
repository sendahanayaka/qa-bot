"""HTML and JSON report generators for QA Bot runs."""

import html
import json
import os
from pathlib import Path
from typing import Any, Dict, List

from qa_bot.core.models import ExecutionEvent, RunRecord, ScreenshotRecord, StepRecord
from qa_bot.core.status import EventType, RunStatus, VerificationStatus
from qa_bot.reporting.sanitizer import sanitize_dict, sanitize_text


def atomic_write_text(target_path: Path, content: str) -> None:
    """Write text atomically using a temporary file and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(target_path.name + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, target_path)


def _esc(value: Any) -> str:
    """Safely HTML-escape and sanitize any dynamic value."""
    if value is None:
        return ""
    return html.escape(sanitize_text(str(value)), quote=True)


def _format_duration(duration_ms: float | None) -> str:
    if duration_ms is None:
        return "-"
    if duration_ms < 1000:
        return f"{duration_ms:.0f} ms"
    return f"{duration_ms / 1000.0:.2f} s"


def _relative_screenshot_href(run_dir: Path, report_dir: Path, shot_rel_or_abs: str) -> str:
    """Compute a portable relative URL from report_dir to the screenshot file."""
    shot_path = Path(shot_rel_or_abs)
    if not shot_path.is_absolute():
        shot_path = (run_dir / shot_path).resolve()
    else:
        shot_path = shot_path.resolve()
    try:
        rel = os.path.relpath(shot_path, report_dir.resolve())
        return rel.replace("\\", "/")
    except ValueError:
        return str(shot_rel_or_abs).replace("\\", "/")


def _status_badge_class(status_val: str) -> str:
    s = status_val.lower()
    if s in ("completed", "verified"):
        return "badge-ok"
    if s in ("failed",):
        return "badge-fail"
    if s in ("uncertain", "interrupted", "cancelled", "timed_out"):
        return "badge-warn"
    return "badge-neutral"


def generate_json_report(record: RunRecord, output_path: Path) -> Path:
    """Write a versioned, sanitized JSON report atomically."""
    record.recalculate_metrics()
    raw = record.model_dump(mode="json")
    sanitized = sanitize_dict(raw)
    atomic_write_text(output_path, json.dumps(sanitized, indent=2, ensure_ascii=False))
    return output_path


def generate_html_report(record: RunRecord, run_dir: Path, output_path: Path) -> Path:
    """Write a self-contained, XSS-safe HTML report with relative screenshot links."""
    record.recalculate_metrics()
    report_dir = output_path.parent
    metrics = record.summary_metrics

    browser_desc = "-"
    if record.browser:
        ch = record.browser.get("channel", "unknown")
        mode = "headless" if record.browser.get("headless") else "headed"
        pid = record.browser.get("pid", "?")
        browser_desc = f"{ch} ({mode}, PID {pid})"

    warnings = [e for e in record.events if e.event_type == EventType.WARNING_GENERATED]
    recoveries = [e for e in record.events if e.event_type == EventType.RECOVERY_ATTEMPTED]
    error_events = [e for e in record.events if e.event_type in (EventType.ACTION_FAILED, EventType.RUN_FAILED)]

    # Build Steps rows
    step_rows_html: List[str] = []
    for idx, step in enumerate(record.steps, start=1):
        shot_links = []
        for ref in step.screenshot_references:
            href = _relative_screenshot_href(run_dir, report_dir, ref)
            fname = Path(ref).name
            shot_links.append(f'<a href="{_esc(href)}" target="_blank">{_esc(fname)}</a>')
        shots_cell = "<br/>".join(shot_links) if shot_links else "-"

        err_cell = "-"
        if step.error_message or step.error_type:
            err_parts = [p for p in (step.error_type, step.error_message) if p]
            err_cell = f'<span class="err-text">{_esc(": ".join(err_parts))}</span>'

        v_badge = _status_badge_class(step.verification_status.value)
        step_rows_html.append(
            "<tr>"
            f"<td>{idx}</td>"
            f"<td><code>{_esc(step.step_id)}</code></td>"
            f"<td>{_esc(step.timestamp.isoformat())}</td>"
            f"<td><strong>{_esc(step.action)}</strong></td>"
            f"<td><code>{_esc(step.target or '-')}</code></td>"
            f'<td class="url-cell">{_esc(step.page_url or "-")}</td>'
            f'<td><span class="badge {v_badge}">{_esc(step.verification_status.value.upper())}</span></td>'
            f"<td>{_esc(_format_duration(step.duration_ms))}</td>"
            f"<td>{_esc(step.verification_evidence or '-')}</td>"
            f"<td>{err_cell}</td>"
            f"<td>{shots_cell}</td>"
            "</tr>"
        )

    steps_table_body = "\n".join(step_rows_html) if step_rows_html else (
        '<tr><td colspan="11" class="empty">No steps recorded.</td></tr>'
    )

    # Build Timeline rows
    event_rows_html: List[str] = []
    for evt in record.events:
        event_rows_html.append(
            "<tr>"
            f"<td>{_esc(evt.timestamp.isoformat())}</td>"
            f"<td><code>{_esc(evt.event_type.value)}</code></td>"
            f"<td><code>{_esc(evt.step_id or '-')}</code></td>"
            f"<td>{_esc(evt.message or '')}</td>"
            "</tr>"
        )
    events_table_body = "\n".join(event_rows_html) if event_rows_html else (
        '<tr><td colspan="4" class="empty">No events recorded.</td></tr>'
    )

    # Build Screenshot gallery
    shot_cards_html: List[str] = []
    for shot in record.screenshots:
        href = _relative_screenshot_href(run_dir, report_dir, shot.file_path)
        shot_cards_html.append(
            '<div class="shot-card">'
            f'<a href="{_esc(href)}" target="_blank">'
            f'<img src="{_esc(href)}" alt="{_esc(shot.label)}" loading="lazy" />'
            "</a>"
            '<div class="shot-meta">'
            f'<strong>{_esc(shot.label)}</strong>'
            f'<span>{_esc(shot.captured_at.isoformat())}</span>'
            f'<span>Step: {_esc(shot.step_id or "-")} | {_esc(shot.byte_size)} bytes</span>'
            f'<span class="url-cell">{_esc(shot.page_url or "")}</span>'
            "</div>"
            "</div>"
        )
    shots_gallery_html = "\n".join(shot_cards_html) if shot_cards_html else (
        '<p class="empty">No screenshots captured.</p>'
    )

    # Build Warnings / Errors / Recoveries
    diagnostics_items: List[str] = []
    if record.error_summary:
        diagnostics_items.append(f'<li class="diag-fail"><strong>Run Error:</strong> {_esc(record.error_summary)}</li>')
    for evt in error_events:
        diagnostics_items.append(
            f'<li class="diag-fail"><strong>[{_esc(evt.event_type.value)}]</strong> {_esc(evt.message)}</li>'
        )
    for evt in warnings:
        diagnostics_items.append(
            f'<li class="diag-warn"><strong>[warning]</strong> {_esc(evt.message)}</li>'
        )
    for evt in recoveries:
        diagnostics_items.append(
            f'<li class="diag-info"><strong>[recovery]</strong> {_esc(evt.message)}</li>'
        )
    diagnostics_html = (
        "<ul>" + "\n".join(diagnostics_items) + "</ul>"
        if diagnostics_items
        else '<p class="empty">No errors, warnings, or recovery attempts recorded.</p>'
    )

    run_badge = _status_badge_class(record.status.value)
    ver_counts = metrics.get("verifications", {})

    scan_sections_html = _render_scan_sections(record.scan_data) if record.scan_data else ""
    downloads_section_html = _render_downloads_section(record)
    visual_section_html = _render_visual_regression_section(record, run_dir, report_dir)
    approvals_section_html = _render_approvals_section(record)

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>QA Bot Report — {_esc(record.run_id)}</title>
  <style>
    :root {{
      --bg: #f6f8fa; --card: #ffffff; --border: #d0d7de; --text: #1f2328; --muted: #59636e;
      --ok-bg: #dafbe1; --ok-fg: #116329;
      --fail-bg: #ffebe9; --fail-fg: #a40e26;
      --warn-bg: #fff8c5; --warn-fg: #6a4c00;
      --neutral-bg: #eaeef2; --neutral-fg: #24292f;
    }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 24px; background: var(--bg); color: var(--text); }}
    .container {{ max-width: 1280px; margin: 0 auto; }}
    .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 20px; margin-bottom: 20px; }}
    h1, h2 {{ margin-top: 0; }}
    h1 {{ font-size: 1.5rem; display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }}
    h2 {{ font-size: 1.15rem; border-bottom: 1px solid var(--border); padding-bottom: 8px; }}
    .badge {{ display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 600; }}
    .badge-ok {{ background: var(--ok-bg); color: var(--ok-fg); }}
    .badge-fail {{ background: var(--fail-bg); color: var(--fail-fg); }}
    .badge-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
    .badge-neutral {{ background: var(--neutral-bg); color: var(--neutral-fg); }}
    .meta-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; font-size: 0.9rem; }}
    .meta-item strong {{ display: block; color: var(--muted); font-size: 0.78rem; text-transform: uppercase; }}
    .metrics-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 12px; }}
    .metric-box {{ background: var(--bg); border: 1px solid var(--border); border-radius: 6px; padding: 12px; text-align: center; }}
    .metric-val {{ font-size: 1.4rem; font-weight: 700; }}
    .metric-lbl {{ font-size: 0.78rem; color: var(--muted); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; }}
    th, td {{ border: 1px solid var(--border); padding: 8px 10px; text-align: left; vertical-align: top; }}
    th {{ background: var(--bg); font-weight: 600; }}
    .url-cell {{ max-width: 240px; word-break: break-all; }}
    .err-text {{ color: var(--fail-fg); }}
    .empty {{ color: var(--muted); font-style: italic; }}
    .gallery {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 16px; }}
    .shot-card {{ border: 1px solid var(--border); border-radius: 6px; overflow: hidden; background: var(--bg); }}
    .shot-card img {{ width: 100%; height: 160px; object-fit: cover; display: block; border-bottom: 1px solid var(--border); }}
    .shot-meta {{ padding: 10px; font-size: 0.8rem; display: flex; flex-direction: column; gap: 4px; }}
    .diag-fail {{ color: var(--fail-fg); margin-bottom: 6px; }}
    .diag-warn {{ color: var(--warn-fg); margin-bottom: 6px; }}
    .diag-info {{ color: var(--text); margin-bottom: 6px; }}
    code {{ background: var(--bg); padding: 1px 4px; border-radius: 4px; font-size: 0.82em; }}
  </style>
</head>
<body>
<div class="container">
  <div class="card">
    <h1>
      QA Bot Execution Report
      <span class="badge {run_badge}">{_esc(record.status.value.upper())}</span>
    </h1>
    <div class="meta-grid">
      <div class="meta-item"><strong>Run ID</strong><code>{_esc(record.run_id)}</code></div>
      <div class="meta-item"><strong>Schema Version</strong>{_esc(record.schema_version)}</div>
      <div class="meta-item"><strong>Started At</strong>{_esc(record.started_at.isoformat())}</div>
      <div class="meta-item"><strong>Ended At</strong>{_esc(record.ended_at.isoformat() if record.ended_at else '-')}</div>
      <div class="meta-item"><strong>Duration</strong>{_esc(_format_duration(record.duration_ms))}</div>
      <div class="meta-item"><strong>Browser</strong>{_esc(browser_desc)}</div>
      <div class="meta-item"><strong>Initial URL</strong><span class="url-cell">{_esc(record.initial_url or '-')}</span></div>
      <div class="meta-item"><strong>Final URL</strong><span class="url-cell">{_esc(record.final_url or '-')}</span></div>
    </div>
  </div>

  <div class="card">
    <h2>Summary Metrics</h2>
    <div class="metrics-grid">
      <div class="metric-box"><div class="metric-val">{_esc(metrics.get('total_steps', 0))}</div><div class="metric-lbl">Total Steps</div></div>
      <div class="metric-box"><div class="metric-val">{_esc(ver_counts.get(VerificationStatus.VERIFIED.value, 0))}</div><div class="metric-lbl">Verified</div></div>
      <div class="metric-box"><div class="metric-val">{_esc(ver_counts.get(VerificationStatus.FAILED.value, 0))}</div><div class="metric-lbl">Failed</div></div>
      <div class="metric-box"><div class="metric-val">{_esc(ver_counts.get(VerificationStatus.UNCERTAIN.value, 0))}</div><div class="metric-lbl">Uncertain</div></div>
      <div class="metric-box"><div class="metric-val">{_esc(metrics.get('total_screenshots', 0))}</div><div class="metric-lbl">Screenshots</div></div>
      <div class="metric-box"><div class="metric-val">{_esc(metrics.get('total_events', 0))}</div><div class="metric-lbl">Events</div></div>
    </div>
  </div>

  <div class="card">
    <h2>Errors, Warnings &amp; Recovery</h2>
    {diagnostics_html}
  </div>

  {scan_sections_html}
  {downloads_section_html}
  {visual_section_html}
  {approvals_section_html}

  <div class="card">
    <h2>Ordered Step History</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead>
          <tr>
            <th>#</th><th>Step ID</th><th>Timestamp</th><th>Action</th><th>Target</th>
            <th>Page URL</th><th>Verification</th><th>Duration</th><th>Evidence</th><th>Error</th><th>Screenshots</th>
          </tr>
        </thead>
        <tbody>
          {steps_table_body}
        </tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h2>Screenshot Evidence</h2>
    <div class="gallery">
      {shots_gallery_html}
    </div>
  </div>

  <div class="card">
    <h2>Execution Timeline</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead>
          <tr><th>Timestamp</th><th>Event Type</th><th>Step ID</th><th>Details</th></tr>
        </thead>
        <tbody>
          {events_table_body}
        </tbody>
      </table>
    </div>
  </div>
</div>
</body>
</html>
"""
    atomic_write_text(output_path, html_doc)
    return output_path


def _render_scan_sections(scan_data: Dict[str, Any]) -> str:
    """Render XSS-escaped HTML sections for Autonomous Scan results."""
    limits = scan_data.get("limits", {})
    reached = scan_data.get("reached", {})
    pages = scan_data.get("discovered_pages", [])
    out_links = scan_data.get("out_of_scope_links", [])
    gen_tests = scan_data.get("generated_tests", [])
    test_results = scan_data.get("test_results", [])

    # 1. Scan Configuration & Limits
    tests_executed = sum(
        1 for tr in test_results
        if str(tr.get("status", "")) in ("executed", "verified", "failed", "uncertain")
    )
    tests_verified = sum(1 for tr in test_results if str(tr.get("status", "")) == "verified")
    tests_failed = sum(1 for tr in test_results if str(tr.get("status", "")) == "failed")
    tests_uncertain = sum(1 for tr in test_results if str(tr.get("status", "")) == "uncertain")
    tests_approval = sum(1 for tr in test_results if str(tr.get("status", "")) == "requires_approval")

    limits_html = (
        '<div class="card">'
        "<h2>Autonomous Scan Summary &amp; Limits</h2>"
        '<div class="meta-grid">'
        f'<div class="meta-item"><strong>Scope</strong>{_esc(scan_data.get("scope", "same-origin"))}</div>'
        f'<div class="meta-item"><strong>Stop Reason</strong><code>{_esc(scan_data.get("stop_reason", "-"))}</code></div>'
        f'<div class="meta-item"><strong>Pages (Visited / Discovered / Max)</strong>{_esc(reached.get("pages_visited", 0))} / {_esc(reached.get("pages_discovered", 0))} / {_esc(limits.get("max_pages", "-"))}</div>'
        f'<div class="meta-item"><strong>Depth (Reached / Max)</strong>{_esc(reached.get("max_depth_reached", 0))} / {_esc(limits.get("max_depth", "-"))}</div>'
        f'<div class="meta-item"><strong>Scan Tests</strong>{_esc(len(gen_tests))} proposed | {_esc(tests_executed)} executed ({_esc(tests_verified)} verified, {_esc(tests_failed)} failed, {_esc(tests_uncertain)} uncertain) | {_esc(tests_approval)} requiring approval</div>'
        f'<div class="meta-item"><strong>AI Test Generation</strong>{_esc(scan_data.get("ai_status_message", "-"))}</div>'
        "</div></div>"
    )

    # 2. Discovered & Visited Pages + Candidate counts
    page_rows = []
    candidate_rows = []
    for p in pages:
        page_rows.append(
            "<tr>"
            f'<td class="url-cell">{_esc(p.get("url", ""))}</td>'
            f'<td>{_esc(p.get("title", "-"))}</td>'
            f'<td>{_esc(p.get("depth", 0))}</td>'
            f'<td>{"Yes" if p.get("visited") else "No"}</td>'
            f'<td>{_esc(len(p.get("links", [])))}</td>'
            f'<td>{_esc(len(p.get("candidate_elements", [])))}</td>'
            f'<td>{_esc(p.get("error") or "-")}</td>'
            "</tr>"
        )
        for c in p.get("candidate_elements", []):
            candidate_rows.append(
                "<tr>"
                f'<td class="url-cell">{_esc(c.get("page_url", ""))}</td>'
                f'<td><code>{_esc(c.get("element_type", ""))}</code></td>'
                f'<td>{_esc(c.get("label") or c.get("accessible_name") or "-")}</td>'
                f'<td><code>{_esc(c.get("selector") or "-")}</code></td>'
                f'<td>{_esc(c.get("safety_classification", "-"))}</td>'
                "</tr>"
            )

    pages_body = "\n".join(page_rows) if page_rows else '<tr><td colspan="7" class="empty">No pages discovered.</td></tr>'
    cands_body = "\n".join(candidate_rows[:100]) if candidate_rows else '<tr><td colspan="5" class="empty">No candidate elements discovered.</td></tr>'

    # 3. Out-of-scope links
    oos_rows = [
        f'<tr><td class="url-cell">{_esc(l.get("url", ""))}</td><td>{_esc(l.get("label") or "-")}</td><td class="url-cell">{_esc(l.get("source_page", ""))}</td></tr>'
        for l in out_links[:100]
    ]
    oos_body = "\n".join(oos_rows) if oos_rows else '<tr><td colspan="3" class="empty">No out-of-scope links recorded.</td></tr>'

    # 4. Generated Tests & Test Results
    res_rows = []
    for tr in test_results:
        st = str(tr.get("status", "not_executed"))
        badge_cls = _status_badge_class(st if st != "requires_approval" else "uncertain")
        res_rows.append(
            "<tr>"
            f'<td><code>{_esc(tr.get("test_id", ""))}</code></td>'
            f'<td>{_esc(tr.get("title", ""))}</td>'
            f'<td>{_esc(tr.get("source", "-"))}</td>'
            f'<td>{_esc(tr.get("safety_classification", "-"))}</td>'
            f'<td><span class="badge {badge_cls}">{_esc(st.upper())}</span></td>'
            f'<td>{_esc(tr.get("evidence") or tr.get("error_message") or "-")}</td>'
            "</tr>"
        )
    tests_body = "\n".join(res_rows) if res_rows else (
        '<tr><td colspan="6" class="empty">No tests generated or executed.</td></tr>'
    )

    return f"""
  {limits_html}
  <div class="card">
    <h2>Discovered &amp; Visited Pages ({_esc(len(pages))})</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead><tr><th>URL</th><th>Title</th><th>Depth</th><th>Visited</th><th>Links</th><th>Candidates</th><th>Error</th></tr></thead>
        <tbody>{pages_body}</tbody>
      </table>
    </div>
  </div>
  <div class="card">
    <h2>Out-of-Scope Links ({_esc(len(out_links))})</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead><tr><th>URL</th><th>Label</th><th>Source Page</th></tr></thead>
        <tbody>{oos_body}</tbody>
      </table>
    </div>
  </div>
  <div class="card">
    <h2>Candidate Elements &amp; Forms</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead><tr><th>Page</th><th>Type</th><th>Label</th><th>Selector</th><th>Safety</th></tr></thead>
        <tbody>{cands_body}</tbody>
      </table>
    </div>
  </div>
  <div class="card">
    <h2>Generated &amp; Executed Scan Tests ({_esc(len(gen_tests))} proposed, {_esc(len(test_results))} tracked)</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead><tr><th>Test ID</th><th>Title</th><th>Source</th><th>Safety</th><th>Status</th><th>Evidence / Notes</th></tr></thead>
        <tbody>{tests_body}</tbody>
      </table>
    </div>
  </div>
"""


def _render_downloads_section(record: RunRecord) -> str:
    """Render observed browser downloads when present in run metadata."""
    extra = getattr(record, "model_extra", None) or {}
    downloads = extra.get("downloads") or []
    if not isinstance(downloads, list) or not downloads:
        return ""

    rows: List[str] = []
    for item in downloads:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "unknown")
        badge = _status_badge_class("completed" if status == "completed" else status)
        fname = item.get("final_filename") or item.get("suggested_filename") or "-"
        size_str = f"{item.get('received_bytes', 0)} / {item.get('total_bytes', 0)}"
        rows.append(
            "<tr>"
            f"<td><code>{_esc(fname)}</code></td>"
            f'<td class="url-cell">{_esc(item.get("url") or "-")}</td>'
            f'<td><span class="badge {badge}">{_esc(status.upper())}</span></td>'
            f"<td>{_esc(size_str)}</td>"
            f"<td><code>{_esc(item.get('file_path') or item.get('error_message') or '-')}</code></td>"
            "</tr>"
        )
    if not rows:
        return ""

    return f"""
  <div class="card">
    <h2>Browser Downloads ({_esc(len(rows))})</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead><tr><th>Filename</th><th>Source URL</th><th>Status</th><th>Bytes (Recv / Total)</th><th>Saved Path / Notes</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
  </div>
"""


def _render_visual_regression_section(record: RunRecord, run_dir: Path, report_dir: Path) -> str:
    """Render pixel-level visual regression comparison results when present."""
    extra = getattr(record, "model_extra", None) or {}
    diffs = extra.get("visual_diffs") or []
    if not isinstance(diffs, list) or not diffs:
        return ""

    rows: List[str] = []
    for item in diffs:
        if not isinstance(item, dict):
            continue
        passed = bool(item.get("passed"))
        badge = "badge-ok" if passed else "badge-fail"
        status_txt = "PASS" if passed else "FAIL"
        b_href = _relative_screenshot_href(run_dir, report_dir, str(item.get("baseline_path") or ""))
        c_href = _relative_screenshot_href(run_dir, report_dir, str(item.get("current_path") or ""))
        d_raw = item.get("diff_path")
        d_cell = (
            f'<a href="{_esc(_relative_screenshot_href(run_dir, report_dir, str(d_raw)))}" target="_blank">Diff PNG</a>'
            if d_raw
            else "-"
        )
        rows.append(
            "<tr>"
            f'<td><span class="badge {badge}">{status_txt}</span></td>'
            f"<td>{_esc(item.get('diff_percentage', 0.0))}% (max {_esc(item.get('threshold_percentage', 1.0))}%)</td>"
            f'<td><a href="{_esc(b_href)}" target="_blank">Baseline</a></td>'
            f'<td><a href="{_esc(c_href)}" target="_blank">Current</a></td>'
            f"<td>{d_cell}</td>"
            f"<td>{_esc(item.get('notes') or '-')}</td>"
            "</tr>"
        )
    if not rows:
        return ""

    return f"""
  <div class="card">
    <h2>Visual Regression Diffs (Pixel Appearance Only)</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead><tr><th>Result</th><th>Pixel Diff</th><th>Baseline</th><th>Current</th><th>Diff Image</th><th>Notes</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
  </div>
"""


def _render_approvals_section(record: RunRecord) -> str:
    """Render consequential action approval requests and decisions."""
    extra = getattr(record, "model_extra", None) or {}
    approvals = extra.get("approvals") or []
    if not isinstance(approvals, list) or not approvals:
        return ""

    rows: List[str] = []
    for item in approvals:
        if not isinstance(item, dict):
            continue
        approved = bool(item.get("approved"))
        badge = "badge-ok" if approved else "badge-fail"
        decision = "APPROVED" if approved else ("TIMED OUT" if item.get("timed_out") else "REJECTED")
        rows.append(
            "<tr>"
            f"<td><strong>{_esc(item.get('action') or '-')}</strong></td>"
            f"<td><code>{_esc(item.get('target') or '-')}</code></td>"
            f"<td>{_esc(item.get('reason') or '-')}</td>"
            f'<td><span class="badge {badge}">{decision}</span></td>'
            f"<td>{_esc(item.get('decided_at') or '-')}</td>"
            f"<td>{'Yes' if item.get('executed') else 'No'}</td>"
            "</tr>"
        )
    if not rows:
        return ""

    return f"""
  <div class="card">
    <h2>Approval Decisions ({_esc(len(rows))})</h2>
    <div style="overflow-x: auto;">
      <table>
        <thead><tr><th>Action</th><th>Target</th><th>Reason</th><th>Decision</th><th>Decided At</th><th>Executed</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
  </div>
"""
