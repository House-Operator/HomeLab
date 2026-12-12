"""backup-apps: Zigbee2MQTT backs itself up through its own API; the zip goes straight to restic.

`bridge/request/backup` (sent over the frontend websocket, which hands it to the normal request
handler) makes Zigbee2MQTT write a fresh coordinator backup and return a base64 zip of its data
folder (database.db, coordinator_backup.json, state.json, configuration; not log/ or ota/).
No Kubernetes access is needed. Mosquitto has no backup API and holds only retained messages that
its clients republish, so it is no longer backed up.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import secrets
import time
import zipfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol, cast

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from homelab_backup import config, restic
from homelab_backup.session import Session
from homelab_bootstrap.console import log
from homelab_bootstrap.errors import BootstrapError
from homelab_bootstrap.redact import scrub
from homelab_bootstrap.tls import trust_context

FILENAME = "zigbee2mqtt-backup.zip"  # restic's stdin filename; the bootstrap restore looks for it
REQUEST_TOPIC = "bridge/request/backup"
RESPONSE_TOPIC = "bridge/response/backup"
REQUIRED_MEMBER = "database.db"  # a backup without the device database is worthless
MAX_MESSAGE = 128 * 1024 * 1024  # websockets' default (1 MiB) is too small for the state dump
TIMEOUT = 180.0


class Socket(Protocol):
    def send(self, message: str) -> None:
        """Send one text frame."""
        raise NotImplementedError

    def recv(self, timeout: float | None = None) -> str | bytes:
        """Receive the next frame, or raise TimeoutError."""
        raise NotImplementedError


OpenSocket = Callable[[str], AbstractContextManager[Socket]]


def _open(url: str) -> AbstractContextManager[Socket]:
    # wss:// to the LAN gateway: system roots + the internal CA (ci/internal-ca.crt).
    context = trust_context() if url.startswith("wss://") else None
    return cast(
        AbstractContextManager[Socket],
        connect(url, open_timeout=15, max_size=MAX_MESSAGE, ssl=context),
    )


def request_backup(url: str, open_socket: OpenSocket = _open, timeout: float = TIMEOUT) -> bytes:
    """Ask Zigbee2MQTT for its backup zip; the answer is matched by a random transaction id."""
    transaction = secrets.token_hex(8)
    deadline = time.monotonic() + timeout
    try:
        with open_socket(url) as socket:
            socket.send(
                json.dumps({"topic": REQUEST_TOPIC, "payload": {"transaction": transaction}})
            )
            while True:  # skip the retained-state dump and unrelated broadcasts
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BootstrapError("Zigbee2MQTT did not answer the backup request in time")
                message: object = json.loads(socket.recv(timeout=remaining))
                if not isinstance(message, dict):
                    continue
                frame = cast(dict[str, object], message)
                payload = frame.get("payload")
                if frame.get("topic") != RESPONSE_TOPIC or not isinstance(payload, dict):
                    continue
                answer = cast(dict[str, object], payload)
                if answer.get("transaction") == transaction:
                    return _zip_from(answer)
    except (OSError, TimeoutError, WebSocketException, ValueError) as error:
        raise BootstrapError(scrub(f"Zigbee2MQTT backup request failed: {error}")) from None


def _zip_from(answer: dict[str, object]) -> bytes:
    if answer.get("status") != "ok":
        raise BootstrapError(scrub(f"Zigbee2MQTT refused the backup: {answer.get('error')}"))
    data = answer.get("data")
    encoded = cast(dict[str, object], data).get("zip") if isinstance(data, dict) else None
    if not isinstance(encoded, str):
        raise BootstrapError("Zigbee2MQTT's backup response has no zip")
    try:
        raw = base64.b64decode(encoded, validate=True)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            if archive.testzip() is not None:
                raise BootstrapError("Zigbee2MQTT's backup zip is corrupt")
    except (binascii.Error, zipfile.BadZipFile):
        raise BootstrapError("Zigbee2MQTT's backup is not a valid zip") from None
    if REQUIRED_MEMBER not in names:
        raise BootstrapError(f"Zigbee2MQTT's backup has no {REQUIRED_MEMBER}")
    return raw


def backup_apps(
    session: Session, *, url: str = config.ZIGBEE2MQTT_WS, open_socket: OpenSocket = _open
) -> None:
    runner = session.runner
    env = restic.environment(session, config.REPO_APPS)
    log.info("requesting a backup from Zigbee2MQTT")
    zipped = request_backup(url, open_socket)
    log.info("received %d bytes", len(zipped))
    restic.ensure_repo(runner, env)
    restic.backup_bytes(runner, env, zipped, FILENAME, ["app", "zigbee2mqtt"])
    restic.prune(runner, env, "app")
