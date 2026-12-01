"""Tests for core models, run IDs, and status values."""

from datetime import datetime, timezone

from qa_bot.core.models import (
    EvidenceReference,
    ExecutionEvent,
    RunMetadata,
    RunResult,
    StepResult,
)
from qa_bot.core.run_id import generate_run_id, is_valid_run_id
from qa_bot.core.status import (
    EngineType,
    EventType,
    ExecutionMode,
    FailureCategory,
    RunStatus,
    StepStatus,
    VerificationStatus,
)


def test_run_id_generation_and_validation():
    run_id1 = generate_run_id()
    run_id2 = generate_run_id()

    assert run_id1 != run_id2
    assert run_id1.startswith("run_")
    assert is_valid_run_id(run_id1)
    assert is_valid_run_id(run_id2)

    # Custom prefix
    custom_id = generate_run_id(prefix="scan")
    assert custom_id.startswith("scan_")
    assert is_valid_run_id(custom_id)

    # Invalid run IDs
    assert not is_valid_run_id("invalid-run-id")
    assert not is_valid_run_id("")
    assert not is_valid_run_id("run_123")


def test_verification_status_values():
    # As per QA Bot Proposal Section 3.7: verified, failed, uncertain, or not verified
    assert VerificationStatus.VERIFIED == "verified"
    assert VerificationStatus.FAILED == "failed"
    assert VerificationStatus.UNCERTAIN == "uncertain"
    assert VerificationStatus.NOT_VERIFIED == "not_verified"


def test_run_metadata_model():
    meta = RunMetadata(
        mode=ExecutionMode.AUTONOMOUS_SCAN,
        target_url="https://example.com",
        tags={"env": "staging"},
    )
    assert meta.run_id.startswith("run_")
    assert meta.mode == ExecutionMode.AUTONOMOUS_SCAN
    assert meta.target_url == "https://example.com"
    assert meta.tags["env"] == "staging"
    assert isinstance(meta.created_at, datetime)


def test_step_result_and_evidence():
    evidence = EvidenceReference(
        evidence_type="screenshot",
        file_path="/path/to/shot.png",
        description="Landing page capture",
    )
    step = StepResult(
        step_number=1,
        action_type="navigate",
        description="Navigate to login page",
        status=StepStatus.COMPLETED,
        engine=EngineType.CDP_BROWSER,
        verification_status=VerificationStatus.VERIFIED,
        evidence=[evidence],
    )
    assert step.action_type == "navigate"
    assert step.status == StepStatus.COMPLETED
    assert step.verification_status == VerificationStatus.VERIFIED
    assert len(step.evidence) == 1
    assert step.evidence[0].evidence_type == "screenshot"


def test_run_result_metrics_recalculation():
    run_id = generate_run_id()
    meta = RunMetadata(run_id=run_id, mode=ExecutionMode.TASK_GUIDED)
    run_res = RunResult(run_id=run_id, status=RunStatus.RUNNING, metadata=meta)

    # Add steps with different outcomes
    step1 = StepResult(
        step_number=1,
        action_type="click",
        status=StepStatus.COMPLETED,
        verification_status=VerificationStatus.VERIFIED,
    )
    step2 = StepResult(
        step_number=2,
        action_type="type",
        status=StepStatus.FAILED,
        verification_status=VerificationStatus.FAILED,
        failure_category=FailureCategory.TARGET_NOT_FOUND,
        error_message="Input field #email not found",
    )
    step3 = StepResult(
        step_number=3,
        action_type="verify",
        status=StepStatus.SKIPPED,
        verification_status=VerificationStatus.NOT_VERIFIED,
    )

    run_res.steps.extend([step1, step2, step3])
    run_res.recalculate_metrics()

    assert run_res.total_steps == 3
    assert run_res.passed_steps == 1
    assert run_res.failed_steps == 1
    assert run_res.skipped_steps == 1
    assert run_res.verifications_summary[VerificationStatus.VERIFIED.value] == 1
    assert run_res.verifications_summary[VerificationStatus.FAILED.value] == 1
    assert run_res.verifications_summary[VerificationStatus.NOT_VERIFIED.value] == 1


def test_execution_event():
    run_id = generate_run_id()
    event = ExecutionEvent(
        run_id=run_id,
        event_type=EventType.RUN_STARTED,
        message="Starting test execution run",
        payload={"worker": "main"},
    )
    assert event.event_id.startswith("evt_")
    assert event.run_id == run_id
    assert event.event_type == EventType.RUN_STARTED
    assert event.payload["worker"] == "main"
