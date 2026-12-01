"""Workflow recording from live actions or persisted RunRecord history with secret redaction."""

import re
from typing import Any, Dict, List, Optional

from qa_bot.ai.models import TargetSpec
from qa_bot.core.models import RunRecord
from qa_bot.core.status import EngineType
from qa_bot.desktop.models import DesktopTargetSpec
from qa_bot.reporting.sanitizer import REDACTED, is_sensitive_key, sanitize_text
from qa_bot.workflows.models import (
    WorkflowDefinition,
    WorkflowParameter,
    WorkflowStep,
    WorkflowTargetMode,
)

_RECORDABLE_ACTIONS = {
    "navigate",
    "click",
    "double_click",
    "type",
    "key",
    "hover",
    "scroll",
    "screenshot",
    "wait",
    "focus_window",
}


def _slugify_id(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "workflow").strip()).strip("_").lower()
    return (slug[:48] or "workflow")


class WorkflowRecorder:
    """Records supported browser and desktop actions into a reusable WorkflowDefinition."""

    def __init__(
        self,
        *,
        workflow_id: Optional[str] = None,
        name: str = "Recorded Workflow",
        description: str = "",
        target_mode: WorkflowTargetMode = WorkflowTargetMode.HYBRID,
        source_run_id: Optional[str] = None,
    ) -> None:
        self.workflow_id = workflow_id or _slugify_id(name)
        self.name = name
        self.description = description
        self.target_mode = target_mode
        self.source_run_id = source_run_id
        self.parameters: Dict[str, WorkflowParameter] = {}
        self.steps: List[WorkflowStep] = []

    def record_step(
        self,
        *,
        engine: EngineType,
        action: str,
        browser_target: Optional[TargetSpec] = None,
        desktop_target: Optional[DesktopTargetSpec] = None,
        url: Optional[str] = None,
        input_text: Optional[str] = None,
        key: Optional[str] = None,
        direction: Optional[str] = None,
        amount: Optional[int] = None,
        wait_seconds: Optional[float] = None,
        expected_outcome: str = "",
        is_consequential: bool = False,
        parameterize_as: Optional[str] = None,
    ) -> Optional[WorkflowStep]:
        if action not in _RECORDABLE_ACTIONS:
            return None

        # Never record bare coordinates
        if desktop_target and desktop_target.has_coordinate_locator() and not desktop_target.has_semantic_locator():
            desktop_target = desktop_target.model_copy(update={"x": None, "y": None})
            if not desktop_target.has_ocr_locator():
                return None

        safe_url = sanitize_text(url) if url else None
        safe_input = input_text
        if action == "type":
            target_hint = (
                (browser_target.describe() if browser_target else "")
                + " "
                + (desktop_target.describe() if desktop_target else "")
            )
            if parameterize_as:
                is_sens = is_sensitive_key(parameterize_as) or is_sensitive_key(target_hint)
                self.parameters[parameterize_as] = WorkflowParameter(
                    type="string",
                    required=True,
                    default=None if is_sens else sanitize_text(input_text or ""),
                    description=f"Input for {action}",
                    sensitive=is_sens,
                )
                safe_input = f"{{{{{parameterize_as}}}}}"
            elif is_sensitive_key(target_hint) or (input_text and sanitize_text(input_text) != input_text):
                param_name = f"secret_input_{len(self.parameters) + 1}"
                self.parameters[param_name] = WorkflowParameter(
                    type="string",
                    required=True,
                    default=None,
                    description="Sensitive input parameter (must be supplied at replay time)",
                    sensitive=True,
                )
                safe_input = f"{{{{{param_name}}}}}"
            else:
                safe_input = sanitize_text(input_text) if input_text is not None else ""

        step = WorkflowStep(
            step_index=len(self.steps) + 1,
            engine=engine,
            action=action,
            browser_target=browser_target,
            desktop_target=desktop_target,
            url=safe_url,
            input_text=safe_input,
            key=sanitize_text(key) if key else None,
            direction=direction,
            amount=amount,
            wait_seconds=wait_seconds,
            expected_outcome=sanitize_text(expected_outcome),
            is_consequential=is_consequential,
        )
        self.steps.append(step)
        return step

    def build(self) -> WorkflowDefinition:
        engines = {s.engine for s in self.steps}
        mode = self.target_mode
        if engines == {EngineType.CDP_BROWSER}:
            mode = WorkflowTargetMode.BROWSER
        elif engines == {EngineType.WINDOWS_DESKTOP}:
            mode = WorkflowTargetMode.DESKTOP
        elif len(engines) > 1:
            mode = WorkflowTargetMode.HYBRID

        return WorkflowDefinition(
            workflow_id=self.workflow_id,
            name=self.name,
            description=self.description,
            target_mode=mode,
            source_run_id=self.source_run_id,
            parameters=self.parameters,
            steps=self.steps,
        )

    @classmethod
    def from_run_record(
        cls,
        record: RunRecord,
        *,
        workflow_id: Optional[str] = None,
        name: Optional[str] = None,
        description: str = "",
    ) -> WorkflowDefinition:
        """Convert a recorded RunRecord into a sanitized, replayable WorkflowDefinition."""
        rec = cls(
            workflow_id=workflow_id or f"wf_{record.run_id[-8:]}",
            name=name or f"Workflow from {record.run_id}",
            description=description or f"Recorded from run {record.run_id}",
            source_run_id=record.run_id,
        )
        for s in record.steps:
            if s.action not in _RECORDABLE_ACTIONS:
                continue
            extra = s.model_extra or {}
            eng_raw = str(extra.get("engine") or ("windows_desktop" if extra.get("window_title") else "cdp_browser"))
            try:
                eng = EngineType(eng_raw)
            except ValueError:
                eng = EngineType.CDP_BROWSER

            b_tgt: Optional[TargetSpec] = None
            d_tgt: Optional[DesktopTargetSpec] = None
            url: Optional[str] = None
            input_txt: Optional[str] = None
            key_val: Optional[str] = None

            if s.action == "navigate":
                url = s.target or s.page_url
            elif s.action == "key":
                key_val = s.target
            elif s.action == "type":
                # Never copy redacted placeholder literals as valid replay text; parameterize instead
                input_txt = REDACTED
                if eng == EngineType.WINDOWS_DESKTOP:
                    d_tgt = DesktopTargetSpec(window_title=extra.get("window_title"), name=s.target)
                else:
                    b_tgt = TargetSpec(selector=s.target) if s.target and (s.target.startswith("#") or s.target.startswith(".")) else TargetSpec(text=s.target)
                rec.record_step(
                    engine=eng,
                    action="type",
                    browser_target=b_tgt,
                    desktop_target=d_tgt,
                    input_text="",
                    parameterize_as=f"input_{len(rec.parameters) + 1}",
                    expected_outcome=s.verification_evidence or "",
                )
                continue
            elif s.action in ("click", "double_click", "hover"):
                if eng == EngineType.WINDOWS_DESKTOP:
                    d_tgt = DesktopTargetSpec(window_title=extra.get("window_title"), name=s.target)
                else:
                    b_tgt = TargetSpec(selector=s.target) if s.target and (s.target.startswith("#") or s.target.startswith(".")) else TargetSpec(text=s.target)
            elif s.action == "focus_window":
                d_tgt = DesktopTargetSpec(window_title=s.target or extra.get("window_title"))

            rec.record_step(
                engine=eng,
                action=s.action,
                browser_target=b_tgt,
                desktop_target=d_tgt,
                url=url,
                input_text=input_txt,
                key=key_val,
                expected_outcome=s.verification_evidence or "",
            )
        return rec.build()
