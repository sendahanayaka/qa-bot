"""AI-assisted task-guided testing, OpenRouter provider, and safety guardrails."""

from qa_bot.ai.agent import TaskGuidedAgent
from qa_bot.ai.exceptions import (
    AICancelledError,
    AIConfigurationError,
    AIError,
    AIProviderError,
    AIRateLimitError,
    AIResponseError,
    AITimeoutError,
    SafetyPolicyError,
)
from qa_bot.ai.guardrails import (
    detect_prompt_injection,
    is_consequential_action,
    sanitize_observation,
    validate_safe_url,
)
from qa_bot.ai.models import (
    AllowedActionType,
    GuidedTestResult,
    PageObservation,
    ProposedAction,
    TargetSpec,
)
from qa_bot.ai.provider import AIProvider, OpenRouterProvider

__all__ = [
    "AICancelledError",
    "AIConfigurationError",
    "AIError",
    "AIProvider",
    "AIProviderError",
    "AIRateLimitError",
    "AIResponseError",
    "AITimeoutError",
    "AllowedActionType",
    "GuidedTestResult",
    "OpenRouterProvider",
    "PageObservation",
    "ProposedAction",
    "SafetyPolicyError",
    "TargetSpec",
    "TaskGuidedAgent",
    "detect_prompt_injection",
    "is_consequential_action",
    "sanitize_observation",
    "validate_safe_url",
]
