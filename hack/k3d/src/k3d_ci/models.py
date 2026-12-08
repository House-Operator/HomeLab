"""Shared pydantic building blocks for reading Kubernetes-style YAML and JSON."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, model_validator

from k3d_ci.yamlio import as_mapping


def _to_text(value: object) -> str:
    return value if isinstance(value, str) else str(value)


# A scalar read as text: YAML may give `1.2` or `true` where a string is meant.
Text = Annotated[str, BeforeValidator(_to_text)]


class Lenient(BaseModel):
    """A read-only view of Kubernetes-style data: unknown fields are ignored and null values
    fall back to the field's default, so a partial object never fails validation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data: object) -> object:
        mapping = as_mapping(data)
        if mapping is None:
            return data
        return {key: value for key, value in mapping.items() if value is not None}
