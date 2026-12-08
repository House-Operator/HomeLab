"""Exceptions for expected, user-facing failures.

The CLI reports any `K3dCiError` as a one-line error (no traceback) and exits non-zero.
"""


class K3dCiError(Exception):
    """Base class for failures the CLI reports without a traceback."""


class ConfigurationError(K3dCiError):
    """Invalid input: arguments, environment or repository content."""


class ToolNotFoundError(K3dCiError):
    """A required command-line tool is not installed."""


class CommandError(K3dCiError):
    """An external command failed or timed out."""


class ClusterError(K3dCiError):
    """The cluster API failed, or the cluster did not reach the expected state in time."""


class VerificationError(K3dCiError):
    """Downloaded content did not match its pinned checksum."""
