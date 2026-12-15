"""Browser planning checks for multi-page tasks."""

from qa_bot.ai.agent import _authenticated, _target_in_observation
from qa_bot.ai.models import AllowedActionType, PageObservation, ProposedAction, TargetSpec


def test_authenticated_session_requires_visible_sign_out_evidence():
    active = PageObservation(url="https://example.com/orders", elements=[
        {"text": "Sign out", "visible": True},
    ])
    signed_out = PageObservation(url="https://example.com/login", elements=[
        {"text": "Sign out", "visible": False}, {"text": "Sign in", "visible": True},
    ])
    assert _authenticated(active)
    assert not _authenticated(signed_out)


def test_missing_selector_is_detected_from_current_observation():
    observation = PageObservation(url="https://example.com/login", elements=[
        {"selector": "#account-email", "role": "textbox", "visible": True},
    ])
    stale = ProposedAction(action=AllowedActionType.CLICK, reasoning="Focus email", target=TargetSpec(selector="#email"))
    current = ProposedAction(action=AllowedActionType.CLICK, reasoning="Focus email", target=TargetSpec(selector="#account-email"))
    assert not _target_in_observation(stale, observation)
    assert _target_in_observation(current, observation)
