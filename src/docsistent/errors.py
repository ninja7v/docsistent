from __future__ import annotations

import re


class LLMError(Exception):
    pass


class NoOdds(LLMError):
    """The server or model does not tell how likely its answers are."""


class Lost(LLMError):
    """The answer did not arrive, but may have to be paid."""


class Unavailable(LLMError):
    """Out of quota, not logged in: every further call would fail too."""


_HOPELESS = re.compile(
    r"usage limit|hit your .*limit|quota|credit balance|insufficient.?(balance|credit|funds)|billing|"
    r"/login|log ?in\b|logged in|sign in|unauthori[sz]ed|authenticat|\bauth method|api.?key",
    re.IGNORECASE,
)


def failure(message: str) -> LLMError:
    """The right kind of error for a provider's message."""
    return (Unavailable if _HOPELESS.search(message) else LLMError)(message)


class TooLarge(Exception):
    """More than the user has agreed to, in calls or characters."""
