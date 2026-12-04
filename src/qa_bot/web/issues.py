"""Evidence-backed issue extraction and classification from QA Bot run artifacts."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from qa_bot.reporting.sanitizer import sanitize_text


def _classify_failure(
    error_type: Optional[str],
    message: str,
) -> tuple[str, str, str, str]:
    """Map error_type/message to (classification, severity, status, detection_source).

    Never classifies an automation/connection error as a confirmed application defect.
    """
    et = (error_type or "").lower()
    msg_l = message.lower()

    if et in ("browser_engine_failure", "desktop_engine_failure", "timeout", "cancelled"):
        return (
            "Infrastructure / Environment Error",
            "High" if et != "cancelled" else "Informational",
            "Needs Investigation",
            "Automation failures",
        )
    if et == "navigation_error" or "chrome-error://" in msg_l:
        return (
            "Infrastructure / Environment Error",
            "High",
            "Needs Investigation",
            "Browser errors",
        )
    if et in ("target_not_found", "target_not_visible", "stale_element", "click_input_failed"):
        return (
            "Automation Error",
            "Medium",
            "Needs Investigation",
            "Automation failures",
        )
    if et in ("verification_failed", "verification_uncertain", "assertion_failed"):
        return (
            "Test Assertion Failure",
            "High" if et == "verification_failed" else "Medium",
            "Confirmed" if et == "verification_failed" else "Needs Investigation",
            "Failed assertions",
        )
    if "javascript" in msg_l or "console" in msg_l or "uncaught" in msg_l:
        return (
            "Application Defect",
            "High",
            "Suspected",
            "JavaScript errors",
        )
    return (
        "Automation Error",
        "Medium",
        "Needs Investigation",
        "Automation failures",
    )


def _screenshot_url(run_id: str, ref: Optional[str]) -> Optional[str]:
    if not ref:
        return None
    name = ref.replace("\\", "/").split("/")[-1]
    if not name:
        return None
    return f"/api/screenshots/{run_id}/{name}"


def extract_issues_from_run(run_id: str, run_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract structured issues from persisted run steps, events, and visual diffs."""
    issues: List[Dict[str, Any]] = []
    steps = run_data.get("steps") or []
    events = run_data.get("events") or []
    extra = run_data.get("model_extra") if isinstance(run_data.get("model_extra"), dict) else {}
    visual_diffs = run_data.get("visual_diffs") or extra.get("visual_diffs") or []

    # 1. Step-level failures / uncertain verifications
    for idx, step in enumerate(steps, start=1):
        status = str(step.get("status") or "").lower()
        ver = str(step.get("verification_status") or "").lower()
        err_msg = step.get("error_message")
        err_type = step.get("error_type")
        if status == "failed" or ver in ("failed", "uncertain") or err_msg:
            raw_msg = str(err_msg or step.get("verification_evidence") or f"Step '{step.get('action')}' did not verify.")
            safe_msg = sanitize_text(raw_msg)
            classification, severity, issue_status, source = _classify_failure(err_type, safe_msg)
            refs = step.get("screenshot_references") or []
            shot_url = _screenshot_url(run_id, refs[-1] if refs else None)
            issues.append(
                {
                    "issue_id": f"{run_id}-step-{step.get('step_id', idx)}",
                    "title": f"Step {idx} ({step.get('action', 'action')}): {err_type or ver or 'failure'}",
                    "description": safe_msg,
                    "severity": severity,
                    "classification": classification,
                    "detection_source": source,
                    "status": issue_status,
                    "run_id": run_id,
                    "step_id": step.get("step_id"),
                    "timestamp": step.get("timestamp"),
                    "evidence_screenshot_url": shot_url,
                    "evidence_screenshot_id": None,
                    "recommendation": (
                        "Inspect the step screenshot and target selector/state to determine whether the UI changed or the application failed to respond."
                    ),
                    "is_ai_suggestion": False,
                }
            )

    # 2. Non-fatal warnings from events
    for idx, evt in enumerate(events, start=1):
        if str(evt.get("event_type") or "") == "warning_generated":
            msg = sanitize_text(str(evt.get("message") or "Warning recorded"))
            issues.append(
                {
                    "issue_id": f"{run_id}-warn-{evt.get('event_id', idx)}",
                    "title": "Execution Warning",
                    "description": msg,
                    "severity": "Low",
                    "classification": "Warning",
                    "detection_source": "Browser errors" if "dialog" in msg.lower() else "Automation failures",
                    "status": "Needs Investigation",
                    "run_id": run_id,
                    "step_id": evt.get("step_id"),
                    "timestamp": evt.get("timestamp"),
                    "evidence_screenshot_url": None,
                    "evidence_screenshot_id": None,
                    "recommendation": "Review the warning context in the execution timeline.",
                    "is_ai_suggestion": False,
                }
            )

    # 3. Visual regression diffs
    if isinstance(visual_diffs, list):
        for idx, diff in enumerate(visual_diffs, start=1):
            if isinstance(diff, dict) and not diff.get("passed", True):
                pct = diff.get("diff_percentage", 0.0)
                thresh = diff.get("threshold_percentage", 1.0)
                issues.append(
                    {
                        "issue_id": f"{run_id}-visual-{idx}",
                        "title": f"Visual Regression Diff ({pct}% > {thresh}%)",
                        "description": sanitize_text(str(diff.get("notes") or f"Pixel difference {pct}% exceeded threshold {thresh}%.")),
                        "severity": "Medium",
                        "classification": "Application Defect",
                        "detection_source": "Visual regression differences",
                        "status": "Suspected",
                        "run_id": run_id,
                        "step_id": None,
                        "timestamp": None,
                        "evidence_screenshot_url": _screenshot_url(run_id, diff.get("diff_path") or diff.get("current_path")),
                        "evidence_screenshot_id": None,
                        "recommendation": "Compare baseline vs current vs diff PNG side-by-side; pixel differences do not automatically confirm functional bugs.",
                        "is_ai_suggestion": False,
                    }
                )

    return issues
