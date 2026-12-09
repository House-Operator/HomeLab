"""Exceptions for expected, user-facing failures (reported as one scrubbed line, no traceback)."""


class BootstrapError(Exception):
    """Base class for failures the CLI reports without a traceback."""


class ConfigurationError(BootstrapError):
    """Invalid or missing operator input."""


class CommandError(BootstrapError):
    """An external command failed or timed out."""


class GuidedStepError(BootstrapError):
    """A manual step was not confirmed, or its effect could not be verified."""


class DestructiveActionError(BootstrapError):
    """A destructive action was needed but not explicitly allowed."""
