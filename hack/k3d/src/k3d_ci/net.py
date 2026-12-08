"""Loopback networking helpers for port-forwards and smoke tests (no external hosts)."""

from __future__ import annotations

import http.client
import socket
import time

LOOPBACK = "127.0.0.1"
HTTP_ERROR_STATUS = 400
CONNECT_RETRY_SECONDS = 0.2


def free_local_port() -> int:
    """A currently unused loopback TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((LOOPBACK, 0))
        port: int = probe.getsockname()[1]
        return port


def wait_until_listening(port: int, *, timeout: float) -> bool:
    """True once something accepts connections on the loopback port."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((LOOPBACK, port), timeout=CONNECT_RETRY_SECONDS):
                return True
        except OSError:
            time.sleep(CONNECT_RETRY_SECONDS)
    return False


def http_get_status(port: int, path: str, *, timeout: float) -> int | None:
    """Status of `GET http://127.0.0.1:<port><path>`, or None if unreachable. Redirects are
    never followed, so a check can never reach beyond the loopback interface."""
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        connection.request("GET", path)
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def is_success(status: int | None) -> bool:
    """curl --fail semantics: any response below 400 counts."""
    return status is not None and status < HTTP_ERROR_STATUS
