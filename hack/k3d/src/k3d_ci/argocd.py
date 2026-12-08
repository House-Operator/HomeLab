"""Argo CD Applications, read with pydantic, and their state as the validation gate sees it."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import Field, ValidationError

from k3d_ci.config import EXPECT_ANNOTATION
from k3d_ci.models import Lenient, Text

APPLICATION_KIND = "Application"
SYNCED = "Synced"
HEALTHY = "Healthy"
SUCCEEDED = "Succeeded"
DEGRADED = "degraded"
SKIP = "skip"
# `degraded`: synced but not gated (hardware/external deps); `skip`: removed from the mirror.
NOT_GATED = frozenset({DEGRADED, SKIP})


class _Metadata(Lenient):
    name: Text = ""
    annotations: dict[str, Text] = Field(default_factory=dict)


class Source(Lenient):
    repo_url: Text = Field(default="", alias="repoURL")
    chart: Text = ""
    target_revision: Text = Field(default="", alias="targetRevision")


class _Spec(Lenient):
    source: Source | None = None
    sources: tuple[Source, ...] = ()


class _Status(Lenient):
    status: Text = ""


class _Operation(Lenient):
    phase: Text = ""
    message: Text = ""


class _Condition(Lenient):
    type: Text = ""
    message: Text = ""


class _ApplicationStatus(Lenient):
    sync: _Status = Field(default_factory=_Status)
    health: _Status = Field(default_factory=_Status)
    operation_state: _Operation = Field(default_factory=_Operation, alias="operationState")
    conditions: tuple[_Condition, ...] = ()


class Application(Lenient):
    """The fields of an Argo CD Application this tool reads (repo file or live object)."""

    kind: Text = ""
    metadata: _Metadata = Field(default_factory=_Metadata)
    spec: _Spec = Field(default_factory=_Spec)
    status: _ApplicationStatus = Field(default_factory=_ApplicationStatus)

    @classmethod
    def parse(cls, document: object) -> Application | None:
        """The Application in `document`, or None if it is not one."""
        try:
            application = cls.model_validate(document)
        except ValidationError:
            return None
        return application if application.kind in {APPLICATION_KIND, ""} else None

    @property
    def name(self) -> str:
        return self.metadata.name

    @property
    def expectation(self) -> str:
        """The `k3d-validate.homelab/expect` annotation ("" when absent)."""
        return self.metadata.annotations.get(EXPECT_ANNOTATION, "")

    @property
    def sources(self) -> tuple[Source, ...]:
        """spec.source plus every entry of spec.sources."""
        single = (self.spec.source,) if self.spec.source else ()
        return single + self.spec.sources


@dataclass(frozen=True)
class AppStatus:
    """The fields the gate looks at. `?` marks a value that could not be read."""

    sync: str = "?"
    health: str = "?"
    phase: str = ""
    error_conditions: tuple[str, ...] = ()

    @classmethod
    def unreachable(cls) -> AppStatus:
        return cls(phase="?")

    @classmethod
    def of(cls, application: Application) -> AppStatus:
        status = application.status
        return cls(
            sync=status.sync.status or "?",
            health=status.health.status or "?",
            phase=status.operation_state.phase,
            error_conditions=tuple(
                condition.type
                for condition in status.conditions
                if condition.type.endswith("Error")
            ),
        )

    @property
    def passes(self) -> bool:
        """Synced AND Healthy AND no *Error condition AND the last operation (hooks included)
        succeeded. Health alone is not enough: an app whose manifests fail to render is
        Healthy/Unknown with a ComparisonError."""
        return (
            self.sync == SYNCED
            and self.health == HEALTHY
            and not self.error_conditions
            and self.phase in {"", SUCCEEDED}
        )

    def __str__(self) -> str:
        return f"{self.sync}|{self.health}|{self.phase}|{' '.join(self.error_conditions)}"


@dataclass(frozen=True)
class LiveApplication:
    """An Application as it exists in the cluster."""

    name: str
    expectation: str
    status: AppStatus
    messages: tuple[str, ...]

    @classmethod
    def of(cls, resource: object) -> LiveApplication | None:
        application = Application.parse(resource)
        if application is None or not application.name:
            return None
        status = application.status
        messages = [f"{condition.type}: {condition.message}" for condition in status.conditions]
        if status.operation_state.message:
            messages.append(status.operation_state.message)
        return cls(
            application.name, application.expectation, AppStatus.of(application), tuple(messages)
        )

    @property
    def gated(self) -> bool:
        return self.expectation not in NOT_GATED
