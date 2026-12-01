"""Exceptions for QA Bot AI providers, schema validation, and safety guardrails."""


class AIError(Exception):
    """Base exception for AI provider and agent errors."""


class AIConfigurationError(AIError):
    """Raised when required AI provider settings (e.g., API key) are missing or invalid."""


class AIProviderError(AIError):
    """Raised when an AI provider request fails."""


class AITimeoutError(AIProviderError):
    """Raised when an AI provider request times out."""


class AIRateLimitError(AIProviderError):
    """Raised when the AI provider returns HTTP 429 rate limit."""


class AIResponseError(AIProviderError):
    """Raised when the AI response is malformed JSON or fails strict schema validation."""


class AICancelledError(AIError):
    """Raised when AI execution is cancelled or interrupted."""


class SafetyPolicyError(AIError):
    """Raised when a proposed action or URL violates safety guardrails."""
