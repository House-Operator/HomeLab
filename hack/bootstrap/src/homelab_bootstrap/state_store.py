"""The OpenTofu state in R2: pull, lock, guarded push, unlock.

The lock is also THE HomeLab operation lock: every run that must not overlap another (tofu-apply,
cluster-upgrade, the bootstrap tool, both nightly backups) takes it and waits for it for a few
minutes instead of failing straight away.

R2 is the single source of truth for `prod.tfstate` but offers no locking to tofu, so this module
adds what is missing with S3 conditional writes, which R2 evaluates atomically:

* the lock is the object `prod.tfstate.lock`, created with `If-None-Match: *` (exactly one creator
  wins); an abandoned lock is replaced with `If-Match: <its etag>` (exactly one taker wins);
* the state is overwritten with `If-Match: <etag we pulled>`: if anyone wrote in between, R2
  refuses (412). Our version is then saved under `prod.tfstate.conflict-*` so nothing is lost and
  the other writer is never overwritten.

The same code serves the CI workflows (`homelab-bootstrap state …`) and the bootstrap tool.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

import boto3  # pyright: ignore[reportMissingTypeStubs]
from botocore.config import Config  # pyright: ignore[reportMissingTypeStubs]
from botocore.exceptions import (  # pyright: ignore[reportMissingTypeStubs]
    BotoCoreError,
    ClientError,
)

from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError, ConfigurationError

STATE_KEY = "prod.tfstate"
LOCK_KEY = f"{STATE_KEY}.lock"
BACKUP_PREFIX = "state-backups/"
BASELINE_FILE = ".r2-baseline"
DEFAULT_LOCK_TTL = 2 * 60 * 60  # a lock older than this is treated as abandoned
DEFAULT_LOCK_WAIT = 5 * 60  # how long a run waits for another one to finish
DEFAULT_POLL = 15
KEEP_BACKUPS = 20
HTTP_NOT_FOUND = 404
PRECONDITION_CODES = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})
MISSING_CODES = frozenset({"NoSuchKey", "NotFound", "404"})
_BOTO_ERRORS = (ClientError, BotoCoreError)


class StateError(BootstrapError):
    """The state in R2 could not be read or written."""


class StateLockedError(StateError):
    """Another run holds the state lock."""


class StateConflictError(StateError):
    """R2 changed while we worked; our state was saved aside, not written over theirs."""


class PreconditionFailedError(Exception):
    """A conditional request was refused (HTTP 412 / 409): the object is not what we expected."""


@dataclass(frozen=True)
class StoredObject:
    body: bytes
    etag: str


class ObjectStore(Protocol):
    """The few S3 operations the state needs; `S3Bucket` is the real one."""

    def get(self, key: str) -> StoredObject | None:
        """The object, or None if the key does not exist; any other failure raises."""
        raise NotImplementedError

    def put(
        self, key: str, body: bytes, *, if_match: str | None = None, if_none_match: bool = False
    ) -> str:
        """Write and return the new ETag; raises PreconditionFailedError if a condition fails.

        `if_match`: only if the current ETag equals it. `if_none_match`: only if the key is absent.
        """
        raise NotImplementedError

    def copy(self, source: str, target: str, *, source_if_match: str | None = None) -> None:
        """Server-side copy, only if the source still has ETag `source_if_match` (when given)."""
        raise NotImplementedError

    def delete(self, key: str) -> None:
        """Remove the key (absent is fine)."""
        raise NotImplementedError

    def keys(self, prefix: str) -> list[str]:
        """Every key starting with `prefix`."""
        raise NotImplementedError


def _error_info(error: Exception) -> tuple[int, str]:
    """(HTTP status, S3 error code) of a botocore error; (0, "") for connection-level ones."""
    response = cast("dict[str, Any]", getattr(error, "response", {}))
    status = int(response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
    return status, str(response.get("Error", {}).get("Code", ""))


def _translate(error: Exception, action: str, key: str) -> Exception:
    status, code = _error_info(error)
    if status in {409, 412} or code in PRECONDITION_CODES:
        return PreconditionFailedError(f"{action} {key}: {code or status}")
    return StateError(f"R2 {action} {key} failed: {code or type(error).__name__}")


class S3Bucket:
    """`ObjectStore` over a boto3 S3 client (Cloudflare R2 speaks the S3 API)."""

    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def get(self, key: str) -> StoredObject | None:
        try:
            result = self._client.get_object(Bucket=self._bucket, Key=key)
            return StoredObject(result["Body"].read(), str(result["ETag"]))
        except _BOTO_ERRORS as error:
            status, code = _error_info(error)
            if status == HTTP_NOT_FOUND or code in MISSING_CODES:
                return None
            raise _translate(error, "read", key) from error

    def put(
        self, key: str, body: bytes, *, if_match: str | None = None, if_none_match: bool = False
    ) -> str:
        extra: dict[str, str] = {}
        if if_match is not None:
            extra["IfMatch"] = if_match
        if if_none_match:
            extra["IfNoneMatch"] = "*"
        try:
            result = self._client.put_object(Bucket=self._bucket, Key=key, Body=body, **extra)
        except _BOTO_ERRORS as error:
            raise _translate(error, "write", key) from error
        return str(result["ETag"])

    def copy(self, source: str, target: str, *, source_if_match: str | None = None) -> None:
        extra = {"CopySourceIfMatch": source_if_match} if source_if_match is not None else {}
        try:
            self._client.copy_object(
                Bucket=self._bucket,
                Key=target,
                CopySource={"Bucket": self._bucket, "Key": source},
                **extra,
            )
        except _BOTO_ERRORS as error:
            raise _translate(error, "copy", source) from error

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except _BOTO_ERRORS as error:
            raise _translate(error, "delete", key) from error

    def keys(self, prefix: str) -> list[str]:
        found: list[str] = []
        token: str | None = None
        while True:
            extra = {"ContinuationToken": token} if token else {}
            try:
                page = self._client.list_objects_v2(Bucket=self._bucket, Prefix=prefix, **extra)
            except _BOTO_ERRORS as error:
                raise _translate(error, "list", prefix) from error
            found += [str(item["Key"]) for item in page.get("Contents", [])]
            token = page.get("NextContinuationToken")
            if not token:
                return found


def make_client(endpoint: str, access_key_id: str, secret_access_key: str) -> Any:
    """A boto3 S3 client for R2."""
    config = Config(  # pyright: ignore[reportUnknownVariableType]
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        retries={"max_attempts": 5, "mode": "standard"},
        # R2 does not take the trailing CRC32 checksums newer botocore adds by default
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )
    return cast(
        "Any",
        boto3.client(  # pyright: ignore[reportUnknownMemberType]
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name="auto",
            config=config,
        ),
    )


@dataclass(frozen=True)
class Baseline:
    """What R2 held when the state was pulled (or last pushed)."""

    etag: str | None  # None: no state in R2 yet
    sha256: str | None

    def dump(self) -> str:
        return json.dumps({"etag": self.etag, "sha256": self.sha256})

    @classmethod
    def load(cls, path: Path) -> Baseline:
        try:
            data = cast("dict[str, Any]", json.loads(path.read_text()))
            return cls(data.get("etag"), data.get("sha256"))
        except (OSError, ValueError) as error:
            raise StateError(
                f"{path.parent} was not filled by `state pull`: no baseline to compare with"
            ) from error


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class StateStore:
    def __init__(
        self,
        store: ObjectStore,
        owner: str,
        *,
        lock_ttl: float = DEFAULT_LOCK_TTL,
        lock_wait: float = DEFAULT_LOCK_WAIT,
        poll: float = DEFAULT_POLL,
        keep_backups: int = KEEP_BACKUPS,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.store = store
        self.owner = owner
        self.lock_ttl = lock_ttl
        self.lock_wait = lock_wait
        self.poll = poll
        self.keep_backups = keep_backups
        self._clock = clock
        self._sleep = sleep
        self._depth = 0  # nested lock() calls by this object; the last unlock() releases

    # ── pull ──────────────────────────────────────────────────────────────────────

    def pull(self, directory: Path) -> Path | None:
        """Fresh copy of the state in `directory`; None if R2 has none yet (first run).

        An unreadable R2 raises: it never means "start from an empty state".
        """
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(mode=0o700, parents=True)
        directory.chmod(0o700)
        current = self.store.get(STATE_KEY)
        if current is None:
            (directory / BASELINE_FILE).write_text(Baseline(None, None).dump())
            log.warning("no %s in R2: starting from an empty state (first run?)", STATE_KEY)
            return None
        if not current.body:
            raise StateError("the state downloaded from R2 is empty")
        path = directory / STATE_KEY
        path.write_bytes(current.body)
        path.chmod(0o600)
        (directory / BASELINE_FILE).write_text(Baseline(current.etag, sha256(current.body)).dump())
        log.info("pulled the state from R2")
        return path

    # ── lock ──────────────────────────────────────────────────────────────────────

    def _lock_body(self) -> bytes:
        return json.dumps({"owner": self.owner, "created": int(self._clock())}).encode()

    @staticmethod
    def _lock_info(body: bytes) -> tuple[str, float]:
        try:
            data = cast("dict[str, Any]", json.loads(body))
            return str(data["owner"]), float(data["created"])
        except (ValueError, KeyError, TypeError):
            return "unknown", 0.0  # unreadable lock: old enough to be taken over

    def _is_mine(self) -> bool:
        held = self.store.get(LOCK_KEY)
        return held is not None and self._lock_info(held.body)[0] == self.owner

    def _try_take(self) -> bool:
        """One attempt; True once the lock is ours."""
        held = self.store.get(LOCK_KEY)
        try:
            if held is None:
                self.store.put(LOCK_KEY, self._lock_body(), if_none_match=True)
            else:
                holder, created = self._lock_info(held.body)
                age = self._clock() - created
                if holder == self.owner:
                    return True
                if age <= self.lock_ttl:
                    log.info("the HomeLab lock is held by %s (for %ds); waiting", holder, int(age))
                    return False
                log.warning(
                    "taking over an abandoned HomeLab lock held by %s for %ds (> %ds)",
                    holder, int(age), int(self.lock_ttl),
                )  # fmt: skip
                self.store.put(LOCK_KEY, self._lock_body(), if_match=held.etag)
        except PreconditionFailedError:
            return False  # someone else got there first
        return self._is_mine()  # read it back: never trust a write we did not see land

    def lock(self) -> None:
        """Take the lock, waiting up to `lock_wait` seconds for whoever holds it.

        Re-entrant for this object: an inner lock()/unlock() pair leaves the outer hold in place.
        """
        if self._depth:
            self._depth += 1
            return
        started = self._clock()
        deadline = started + self.lock_wait
        while not self._try_take():
            if self._clock() >= deadline:
                held = self.store.get(LOCK_KEY)
                who = self._lock_info(held.body)[0] if held else "unknown"
                raise StateLockedError(
                    f"could not take the HomeLab lock within {int(self.lock_wait)}s (held by "
                    f"{who}). Run again when that run has finished; if it is dead, delete "
                    f"{LOCK_KEY} in the bucket."
                )
            self._sleep(self.poll)
        self._depth = 1
        waited = int(self._clock() - started)
        log.info(
            "holding the HomeLab lock as %s%s", self.owner, f" (waited {waited}s)" if waited else ""
        )

    def unlock(self) -> None:
        """Release the lock if, and only if, this owner holds it (the outermost call releases)."""
        if self._depth > 1:
            self._depth -= 1
            return
        self._depth = 0
        if self._is_mine():
            self.store.delete(LOCK_KEY)
            log.info("released the HomeLab lock")
        else:
            log.info("the HomeLab lock is not held by %s; leaving it alone", self.owner)

    @contextlib.contextmanager
    def hold(self) -> Generator[None]:
        """`with store.hold():` — wait for the lock, run, always release."""
        self.lock()
        try:
            yield
        finally:
            self.unlock()

    # ── push ──────────────────────────────────────────────────────────────────────

    def _stamp(self) -> str:
        return datetime.fromtimestamp(self._clock(), UTC).strftime("%Y%m%dT%H%M%SZ")

    def _prune_backups(self) -> None:
        for key in sorted(self.store.keys(BACKUP_PREFIX), reverse=True)[self.keep_backups :]:
            with contextlib.suppress(StateError):
                self.store.delete(key)

    def _save_aside(self, data: bytes) -> str:
        key = f"{STATE_KEY}.conflict-{self._stamp()}"
        self.store.put(key, data)
        return key

    def push(self, directory: Path) -> str:
        """Upload the state if R2 still holds the version we pulled.

        Returns "uploaded", "unchanged" or "skipped" (no state file). Raises StateConflictError
        (after saving our version aside) if R2 changed meanwhile.
        """
        path = directory / STATE_KEY
        if not path.is_file() or path.stat().st_size == 0:
            log.info("no state file to upload")
            return "skipped"
        baseline = Baseline.load(directory / BASELINE_FILE)
        if not self._is_mine():
            raise StateError(f"the state lock is not held by {self.owner}; refusing to write")
        data = path.read_bytes()
        digest = sha256(data)
        if digest == baseline.sha256:
            log.info("the state is unchanged; nothing to upload")
            return "unchanged"
        try:
            self._backup_previous(baseline)
            etag = self.store.put(
                STATE_KEY, data, if_match=baseline.etag, if_none_match=baseline.etag is None
            )
        except PreconditionFailedError as error:
            aside = self._save_aside(data)
            raise StateConflictError(
                f"R2 {STATE_KEY} changed while this run was working: not overwriting it. Our "
                f"version is saved as {aside}; reconcile by hand before the next run."
            ) from error
        stored = self.store.get(STATE_KEY)
        if stored is None or sha256(stored.body) != digest:
            raise StateError("R2 does not hold the state that was just uploaded")
        (directory / BASELINE_FILE).write_text(Baseline(etag, digest).dump())
        log.info("uploaded the encrypted state to R2 (verified)")
        return "uploaded"

    def _backup_previous(self, baseline: Baseline) -> None:
        """Keep the version being replaced (only if it is still the one we pulled)."""
        if baseline.etag is None:
            return
        try:
            self.store.copy(
                STATE_KEY, f"{BACKUP_PREFIX}{STATE_KEY}.{self._stamp()}",
                source_if_match=baseline.etag,
            )  # fmt: skip
            self._prune_backups()
        except StateError as error:  # a failed backup must not stop the state being saved
            log.warning("could not keep the previous state under %s: %s", BACKUP_PREFIX, error)


def state_owner_from_env(env: Mapping[str, str] | None = None) -> str:
    """Who holds the lock for this process: STATE_OWNER, else the GitHub Actions run."""
    env = os.environ if env is None else env
    owner = env.get("STATE_OWNER")
    if owner:
        return owner
    run_id = env.get("GITHUB_RUN_ID")
    if run_id:
        return f"github-run-{run_id}-{env.get('GITHUB_RUN_ATTEMPT', '1')}"
    raise ConfigurationError(
        "set STATE_OWNER (or run inside GitHub Actions) to name the lock holder"
    )
