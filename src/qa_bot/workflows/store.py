"""Workflow storage, versioning, parameter substitution, and pre-execution validation."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

from qa_bot.ai.exceptions import SafetyPolicyError
from qa_bot.ai.guardrails import validate_safe_url
from qa_bot.core.status import EngineType
from qa_bot.reporting.generators import atomic_write_text
from qa_bot.reporting.sanitizer import is_sensitive_key, sanitize_text
from qa_bot.workflows.models import (
    _PARAM_PLACEHOLDER_RE,
    _SAFE_WORKFLOW_ID_RE,
    WorkflowDefinition,
    WorkflowStep,
)


class WorkflowValidationError(ValueError):
    """Raised when a workflow definition or its parameters fail validation."""


def substitute_placeholders(value: Optional[str], params: Dict[str, Any]) -> Optional[str]:
    if value is None:
        return None

    def _repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in params:
            return match.group(0)
        return str(params[key])

    return _PARAM_PLACEHOLDER_RE.sub(_repl, value)


def validate_workflow_and_params(
    workflow: WorkflowDefinition,
    provided_params: Optional[Dict[str, Any]] = None,
    *,
    allow_local: bool = False,
    allowed_domains: Optional[List[str]] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """Validate workflow structure, parameter requirements, and safety constraints."""
    errors: List[str] = []
    resolved: Dict[str, Any] = {}
    provided = dict(provided_params or {})

    if not workflow.steps:
        errors.append("Workflow has zero steps.")

    # Resolve & validate declared parameters
    for pname, pdef in workflow.parameters.items():
        if pname in provided and provided[pname] is not None:
            resolved[pname] = provided[pname]
        elif pdef.default is not None:
            resolved[pname] = pdef.default
        elif pdef.required:
            errors.append(f"Missing required workflow parameter '{pname}'.")

    # Include any extra provided params that are non-sensitive or declared
    for pname, pval in provided.items():
        if pname not in resolved:
            resolved[pname] = pval

    # Validate each step
    for step in workflow.steps:
        # Check unresolved placeholders
        for field_name in ("url", "input_text", "key"):
            raw_val = getattr(step, field_name)
            if isinstance(raw_val, str):
                for m in _PARAM_PLACEHOLDER_RE.finditer(raw_val):
                    if m.group(1) not in resolved:
                        errors.append(
                            f"Step {step.step_index} ({step.action}) references unresolved parameter '{{{{{m.group(1)}}}}}'."
                        )

        if step.action == "navigate" and step.url:
            eff_url = substitute_placeholders(step.url, resolved) or ""
            if not _PARAM_PLACEHOLDER_RE.search(eff_url):
                try:
                    validate_safe_url(
                        eff_url,
                        allow_local=allow_local,
                        allowed_domains=allowed_domains or [],
                    )
                except SafetyPolicyError as exc:
                    errors.append(f"Step {step.step_index} unsafe URL: {exc}")

        # Reject bare coordinate-only steps in workflow templates without semantic locator
        if step.engine == EngineType.VISION_FALLBACK and step.desktop_target:
            if (
                step.desktop_target.has_coordinate_locator()
                and not step.desktop_target.has_semantic_locator()
                and not step.desktop_target.has_ocr_locator()
            ):
                errors.append(
                    f"Step {step.step_index} ({step.action}) uses bare coordinates without a semantic or OCR target; "
                    "blind coordinate replay is disallowed."
                )

    if errors:
        raise WorkflowValidationError("; ".join(errors))
    return resolved, errors


class WorkflowStore:
    """Persists, versions, loads, and lists WorkflowDefinition files."""

    def __init__(self, workflows_dir: Path | str) -> None:
        self.workflows_dir = Path(workflows_dir)
        self.workflows_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_path(self, workflow_id_or_path: str) -> Path:
        candidate_file = Path(workflow_id_or_path)
        if candidate_file.is_file():
            return candidate_file
        if workflow_id_or_path.lower().endswith(".json") or "/" in workflow_id_or_path or "\\" in workflow_id_or_path:
            raise FileNotFoundError(f"Workflow file '{workflow_id_or_path}' does not exist.")
        if not _SAFE_WORKFLOW_ID_RE.match(workflow_id_or_path):
            raise ValueError(f"Invalid workflow ID '{workflow_id_or_path}'.")
        return self.workflows_dir / f"{workflow_id_or_path}.json"

    def save(self, workflow: WorkflowDefinition) -> Path:
        """Save workflow, auto-incrementing version if workflow_id already exists."""
        path = self.workflows_dir / f"{workflow.workflow_id}.json"
        if path.is_file():
            try:
                existing = WorkflowDefinition.model_validate_json(path.read_text(encoding="utf-8"))
                if workflow.version <= existing.version:
                    workflow.version = existing.version + 1
                workflow.created_at = existing.created_at
            except Exception:
                pass
        workflow.updated_at = datetime.now(timezone.utc)

        # Sanitize non-sensitive metadata and parameter defaults before saving
        for pname, pdef in workflow.parameters.items():
            if pdef.sensitive or is_sensitive_key(pname):
                pdef.sensitive = True
                pdef.default = None
            elif isinstance(pdef.default, str):
                pdef.default = sanitize_text(pdef.default)

        atomic_write_text(path, workflow.model_dump_json(indent=2))
        return path

    def load(self, workflow_id_or_path: str) -> WorkflowDefinition:
        path = self._resolve_path(workflow_id_or_path)
        if not path.is_file():
            raise FileNotFoundError(f"Workflow '{workflow_id_or_path}' does not exist at {path}.")
        return WorkflowDefinition.model_validate_json(path.read_text(encoding="utf-8"))

    def list_workflows(self) -> List[WorkflowDefinition]:
        items: List[WorkflowDefinition] = []
        for f in sorted(self.workflows_dir.glob("*.json")):
            try:
                items.append(WorkflowDefinition.model_validate_json(f.read_text(encoding="utf-8")))
            except Exception:
                continue
        return items
