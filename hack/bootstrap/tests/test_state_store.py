# pyright: basic
"""The R2 state: pull / lock / guarded push / unlock, and the boto3 adapter."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from conftest import MemoryStore
from homelab_bootstrap import state_store
from homelab_bootstrap.state_store import (
    PreconditionFailedError,
    S3Bucket,
    StateConflictError,
    StateError,
    StateLockedError,
    StateStore,
    make_client,
    sha256,
)

STATE = "prod.tfstate"
LOCK = "prod.tfstate.lock"


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def store_for(bucket: MemoryStore, owner: str, clock: Clock | None = None, **kw) -> StateStore:
    clock = clock or Clock()
    return StateStore(bucket, owner, clock=clock, sleep=clock.sleep, **kw)


def seed(bucket: MemoryStore, key: str, body: bytes) -> None:
    bucket.put(key, body)


# ── pull ──────────────────────────────────────────────────────────────────────────────


def test_pull_writes_a_fresh_private_copy(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"v1")
    target = tmp_path / "tfstate"
    target.mkdir()
    (target / "stale-from-an-earlier-job").write_text("x")
    path = store_for(bucket, "a").pull(target)
    assert path is not None
    assert path == target / STATE
    assert path.read_bytes() == b"v1"
    assert path.stat().st_mode & 0o777 == 0o600
    assert target.stat().st_mode & 0o777 == 0o700
    assert not (target / "stale-from-an-earlier-job").exists()


def test_pull_of_an_absent_state_is_a_first_run(tmp_path: Path) -> None:
    assert store_for(MemoryStore(), "a").pull(tmp_path / "d") is None


def test_pull_never_treats_an_unreadable_r2_as_empty(tmp_path: Path) -> None:
    bucket = MemoryStore()
    bucket.unreachable = True
    with pytest.raises(StateError, match="unreachable"):
        store_for(bucket, "a").pull(tmp_path / "d")


def test_pull_rejects_an_empty_object(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"")
    with pytest.raises(StateError, match="empty"):
        store_for(bucket, "a").pull(tmp_path / "d")


# ── lock ──────────────────────────────────────────────────────────────────────────────


def test_only_one_owner_holds_the_lock() -> None:
    bucket = MemoryStore()
    store_for(bucket, "a").lock()
    with pytest.raises(StateLockedError, match="held by a"):
        store_for(bucket, "b", lock_wait=30, poll=10).lock()


def test_a_waiting_owner_gets_the_lock_once_it_is_released() -> None:
    bucket = MemoryStore()
    clock = Clock()
    first = store_for(bucket, "a", clock)
    first.lock()
    second = store_for(bucket, "b", clock, lock_wait=60, poll=10)
    original_sleep = clock.sleep

    def release_after_the_first_wait(seconds: float) -> None:
        original_sleep(seconds)
        first.unlock()

    second._sleep = release_after_the_first_wait
    second.lock()
    assert json.loads(bucket.objects[LOCK])["owner"] == "b"


def test_locking_twice_by_the_same_owner_is_fine() -> None:
    bucket = MemoryStore()
    store = store_for(bucket, "a")
    store.lock()
    store.lock()


def test_an_inner_lock_does_not_release_the_outer_one() -> None:
    bucket = MemoryStore()
    store = store_for(bucket, "a")
    store.lock()
    store.lock()  # e.g. the infrastructure phase inside the whole-run lock
    store.unlock()
    assert LOCK in bucket.objects
    store.unlock()
    assert LOCK not in bucket.objects


def test_hold_releases_the_lock_even_when_the_work_fails() -> None:
    bucket = MemoryStore()

    def failing_work() -> None:
        with store_for(bucket, "a").hold():
            assert LOCK in bucket.objects
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        failing_work()
    assert LOCK not in bucket.objects


def test_runs_wait_five_minutes_by_default() -> None:
    assert state_store.DEFAULT_LOCK_WAIT == 5 * 60


def test_an_abandoned_lock_is_taken_over() -> None:
    bucket = MemoryStore()
    clock = Clock()
    store_for(bucket, "dead", clock).lock()
    clock.now += 3 * 60 * 60
    store_for(bucket, "b", clock).lock()
    assert json.loads(bucket.objects[LOCK])["owner"] == "b"


def test_a_lost_takeover_race_does_not_steal_the_lock() -> None:
    bucket = MemoryStore()
    clock = Clock()
    store_for(bucket, "dead", clock).lock()
    clock.now += 3 * 60 * 60

    def rival_wins(key: str) -> None:
        if key == LOCK:
            bucket.on_write.clear()
            bucket.put(LOCK, json.dumps({"owner": "rival", "created": clock.now}).encode())

    bucket.on_write.append(rival_wins)
    with pytest.raises(StateLockedError, match="rival"):
        store_for(bucket, "b", clock, lock_wait=0).lock()


def test_an_unreadable_lock_counts_as_abandoned() -> None:
    bucket = MemoryStore()
    seed(bucket, LOCK, b"not json")
    store_for(bucket, "b").lock()
    assert json.loads(bucket.objects[LOCK])["owner"] == "b"


def test_unlock_only_removes_our_own_lock() -> None:
    bucket = MemoryStore()
    store_for(bucket, "a").lock()
    store_for(bucket, "b").unlock()
    assert LOCK in bucket.objects
    store_for(bucket, "a").unlock()
    assert LOCK not in bucket.objects


# ── push ──────────────────────────────────────────────────────────────────────────────


def pulled(bucket: MemoryStore, tmp_path: Path, owner: str = "a") -> tuple[StateStore, Path]:
    store = store_for(bucket, owner)
    directory = tmp_path / owner
    store.pull(directory)
    return store, directory


def test_push_uploads_a_changed_state_and_keeps_the_previous_one(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"v1")
    store, directory = pulled(bucket, tmp_path)
    store.lock()
    (directory / STATE).write_bytes(b"v2")
    assert store.push(directory) == "uploaded"
    assert bucket.objects[STATE] == b"v2"
    assert [bucket.objects[k] for k in bucket.keys("state-backups/")] == [b"v1"]
    # the baseline moved on: a second push of the same bytes has nothing to do
    assert store.push(directory) == "unchanged"


def test_push_of_an_unchanged_state_writes_nothing(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"v1")
    store, directory = pulled(bucket, tmp_path)
    store.lock()
    versions = bucket.versions
    assert store.push(directory) == "unchanged"
    assert bucket.versions == versions


def test_first_push_creates_the_state_only_if_still_absent(tmp_path: Path) -> None:
    bucket = MemoryStore()
    store, directory = pulled(bucket, tmp_path)
    store.lock()
    (directory / STATE).write_bytes(b"first")
    seed(bucket, STATE, b"someone-was-faster")
    with pytest.raises(StateConflictError):
        store.push(directory)
    assert bucket.objects[STATE] == b"someone-was-faster"


def test_push_never_overwrites_a_newer_state(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"v1")
    store, directory = pulled(bucket, tmp_path)
    store.lock()
    (directory / STATE).write_bytes(b"ours")
    seed(bucket, STATE, b"theirs")  # written by someone else after our pull
    with pytest.raises(StateConflictError, match="conflict-"):
        store.push(directory)
    assert bucket.objects[STATE] == b"theirs"
    saved = [k for k in bucket.objects if k.startswith(f"{STATE}.conflict-")]
    assert [bucket.objects[k] for k in saved] == [b"ours"]


def test_push_requires_the_lock(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"v1")
    store, directory = pulled(bucket, tmp_path)
    (directory / STATE).write_bytes(b"v2")
    with pytest.raises(StateError, match="lock is not held"):
        store.push(directory)
    assert bucket.objects[STATE] == b"v1"


def test_push_requires_a_directory_filled_by_pull(tmp_path: Path) -> None:
    store = store_for(MemoryStore(), "a")
    (tmp_path / STATE).write_bytes(b"x")
    with pytest.raises(StateError, match="no baseline"):
        store.push(tmp_path)


def test_push_without_a_state_file_is_skipped(tmp_path: Path) -> None:
    bucket = MemoryStore()
    store, directory = pulled(bucket, tmp_path)
    assert store.push(directory) == "skipped"


def test_a_failed_backup_does_not_stop_the_state_being_saved(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"v1")
    store, directory = pulled(bucket, tmp_path)
    store.lock()
    (directory / STATE).write_bytes(b"v2")

    def broken_copy(*_args: object, **_kwargs: object) -> None:
        raise StateError("R2 copy failed")

    bucket.copy = broken_copy  # type: ignore[method-assign]
    assert store.push(directory) == "uploaded"
    assert bucket.objects[STATE] == b"v2"


def test_only_the_newest_backups_are_kept(tmp_path: Path) -> None:
    bucket = MemoryStore()
    clock = Clock()
    seed(bucket, STATE, b"v0")
    for n in range(1, 6):
        store = store_for(bucket, "a", clock, keep_backups=3)
        directory = tmp_path / f"run{n}"
        store.pull(directory)
        store.lock()
        (directory / STATE).write_bytes(f"v{n}".encode())
        store.push(directory)
        store.unlock()
        clock.now += 10
    assert [bucket.objects[k] for k in bucket.keys("state-backups/")] == [b"v2", b"v3", b"v4"]


def test_a_corrupted_upload_is_detected(tmp_path: Path) -> None:
    bucket = MemoryStore()
    seed(bucket, STATE, b"v1")
    store, directory = pulled(bucket, tmp_path)
    store.lock()
    (directory / STATE).write_bytes(b"v2")
    real_put = bucket.put

    def lossy_put(key: str, body: bytes, **kw: object) -> str:
        return real_put(key, body[:1] if key == STATE else body, **kw)  # type: ignore[arg-type]

    bucket.put = lossy_put  # type: ignore[method-assign]
    with pytest.raises(StateError, match="does not hold the state"):
        store.push(directory)


# ── the boto3 adapter ─────────────────────────────────────────────────────────────────


def client_and_stub():
    client = make_client("https://acct.r2.cloudflarestorage.com", "AKIAEXAMPLE", "secret-example")
    return client, Stubber(client)


def refuse(stub: Stubber, method: str, code: str, status: int) -> None:
    stub.add_client_error(method, service_error_code=code, http_status_code=status)


def test_conditional_headers_are_sent_as_botocore_parameters() -> None:
    client, stub = client_and_stub()
    bucket = S3Bucket(client, "b")
    stub.add_response(
        "put_object",
        {"ETag": '"e1"'},
        {"Bucket": "b", "Key": LOCK, "Body": b"x", "IfNoneMatch": "*"},
    )
    stub.add_response(
        "put_object",
        {"ETag": '"e2"'},
        {"Bucket": "b", "Key": STATE, "Body": b"y", "IfMatch": '"e1"'},
    )
    stub.add_response(
        "copy_object",
        {},
        {
            "Bucket": "b",
            "Key": "k",
            "CopySource": {"Bucket": "b", "Key": STATE},
            "CopySourceIfMatch": '"e1"',
        },
    )
    with stub:
        assert bucket.put(LOCK, b"x", if_none_match=True) == '"e1"'
        assert bucket.put(STATE, b"y", if_match='"e1"') == '"e2"'
        bucket.copy(STATE, "k", source_if_match='"e1"')
        stub.assert_no_pending_responses()


def test_a_refused_precondition_is_translated() -> None:
    client, stub = client_and_stub()
    bucket = S3Bucket(client, "b")
    refuse(stub, "put_object", "PreconditionFailed", 412)
    refuse(stub, "put_object", "ConditionalRequestConflict", 409)
    with stub:
        with pytest.raises(PreconditionFailedError):
            bucket.put(LOCK, b"x", if_none_match=True)
        with pytest.raises(PreconditionFailedError):
            bucket.put(LOCK, b"x", if_none_match=True)


def test_get_distinguishes_absent_from_unreadable() -> None:
    client, stub = client_and_stub()
    bucket = S3Bucket(client, "b")
    refuse(stub, "get_object", "NoSuchKey", 404)
    refuse(stub, "get_object", "AccessDenied", 403)
    stub.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(b"abc"), 3), "ETag": '"e"'},
        {"Bucket": "b", "Key": STATE},
    )
    with stub:
        assert bucket.get(STATE) is None
        with pytest.raises(StateError, match="AccessDenied"):
            bucket.get(STATE)
        found = bucket.get(STATE)
    assert found is not None
    assert (found.body, found.etag) == (b"abc", '"e"')


def test_keys_follows_pagination() -> None:
    client, stub = client_and_stub()
    bucket = S3Bucket(client, "b")
    stub.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": "p/1"}], "NextContinuationToken": "t", "IsTruncated": True},
        {"Bucket": "b", "Prefix": "p/"},
    )
    stub.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": "p/2"}]},
        {"Bucket": "b", "Prefix": "p/", "ContinuationToken": "t"},
    )
    with stub:
        assert bucket.keys("p/") == ["p/1", "p/2"]


def test_the_client_avoids_checksum_headers_r2_rejects() -> None:
    client = make_client("https://acct.r2.cloudflarestorage.com", "AKIAEXAMPLE", "secret-example")
    config = client.meta.config
    assert config.request_checksum_calculation == "when_required"
    assert config.signature_version == "s3v4"
    assert client.meta.region_name == "auto"


def test_sha256_helper() -> None:
    assert sha256(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert state_store.STATE_KEY == STATE
