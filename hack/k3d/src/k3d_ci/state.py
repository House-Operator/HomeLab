"""State a local `bootstrap` leaves for later `validate`/`teardown` runs (hack/k3d/.state.json).

In CI every step gets its context from the environment instead.
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from k3d_ci.errors import ConfigurationError

PRIVATE_FILE_MODE = 0o600


class RunState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ci_ref: str

    def save(self, path: Path) -> None:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE_MODE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(self.model_dump_json(indent=2) + "\n")

    @classmethod
    def load(cls, path: Path) -> RunState | None:
        try:
            return cls.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, ValidationError) as error:
            raise ConfigurationError(f"unreadable run state {path}; delete it") from error

    @staticmethod
    def clear(path: Path) -> None:
        path.unlink(missing_ok=True)
