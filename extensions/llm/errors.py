"""Exceptions raised by the LLM package."""


class LLMResponseException(Exception):
    """A generation failed: connection refused, HTTP error, timeout or an
    unusable response."""


class LLMUnavailable(LLMResponseException):
    """The backend, the model or a required capability (images, video) is not
    available, so the request was not sent."""


class LLMGenerationCancelled(Exception):
    """The caller cancelled the generation through its CancelToken.

    Not a subclass of LLMResponseException: a cancellation is not a backend
    failure and must not count towards a client's failure threshold."""
