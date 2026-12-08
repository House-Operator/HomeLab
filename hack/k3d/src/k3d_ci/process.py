"""The single place that starts external processes.

Commands are argv lists with the executable resolved to an absolute path; a shell is never
involved. Arguments are plain `str`, so a pydantic `SecretStr` cannot end up on a command
line by accident, and secret environment variables are withheld from every child process.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections import deque
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from k3d_ci.console import log
from k3d_ci.errors import CommandError, ToolNotFoundError

DEFAULT_TIMEOUT_SECONDS = 15 * 60
STOP_TIMEOUT_SECONDS = 5
ERROR_TAIL_LINES = 20


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class CommandRunner:
    """Runs command-line tools safely: no shell, timeouts, no secrets in their environment."""

    def __init__(self, environ: Mapping[str, str], *, withheld: Collection[str] = ()) -> None:
        hidden = {name.upper() for name in withheld}
        self._environ = {
            name: value for name, value in environ.items() if name.upper() not in hidden
        }

    def executable(self, tool: str) -> str:
        path = shutil.which(tool, path=self._environ.get("PATH"))
        if path is None:
            raise ToolNotFoundError(f"required tool not found on PATH: {tool}")
        return path

    def require(self, *tools: str) -> None:
        path = self._environ.get("PATH")
        missing = [tool for tool in tools if shutil.which(tool, path=path) is None]
        if missing:
            raise ToolNotFoundError(f"required tools not found on PATH: {', '.join(missing)}")

    def run(
        self,
        tool: str,
        *args: str,
        input_text: str | None = None,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        check: bool = True,
    ) -> CommandResult:
        """Run to completion with captured output; raise `CommandError` on failure if `check`."""
        argv = [self.executable(tool), *args]
        display = " ".join([tool, *args])
        log.debug("$ %s", display)
        try:
            completed = subprocess.run(
                argv,
                input=input_text,
                capture_output=True,
                text=True,
                cwd=cwd,
                env={**self._environ, **(env or {})},
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise CommandError(f"timed out after {timeout:g}s: {display}") from error
        result = CommandResult(completed.returncode, completed.stdout, completed.stderr)
        if check and not result.ok:
            raise CommandError(_failure(display, result.returncode, result.stderr or result.stdout))
        return result

    def stream(
        self,
        tool: str,
        *args: str,
        cwd: Path | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Run a long command, relaying its combined output through the logger as it arrives."""
        argv = [self.executable(tool), *args]
        display = " ".join([tool, *args])
        log.debug("$ %s", display)
        tail: deque[str] = deque(maxlen=ERROR_TAIL_LINES)
        expired = threading.Event()
        with subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=cwd,
            env=self._environ,
        ) as process:

            def expire() -> None:
                expired.set()
                process.kill()

            timer = threading.Timer(timeout, expire)
            timer.start()
            try:
                for line in process.stdout or ():
                    text = line.rstrip("\n")
                    tail.append(text)
                    log.info("  %s", text)
                returncode = process.wait()
            finally:
                timer.cancel()
        if expired.is_set():
            raise CommandError(f"timed out after {timeout:g}s: {display}")
        if returncode != 0:
            raise CommandError(_failure(display, returncode, "\n".join(tail)))

    @contextmanager
    def background(self, tool: str, *args: str) -> Generator[subprocess.Popen[str]]:
        """Start a long-running helper (e.g. a port-forward) and always stop it afterwards."""
        argv = [self.executable(tool), *args]
        log.debug("$ %s &", " ".join([tool, *args]))
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            env=self._environ,
        )
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _failure(display: str, returncode: int, output: str) -> str:
    tail = "\n".join(output.strip().splitlines()[-ERROR_TAIL_LINES:])
    message = f"command failed (exit {returncode}): {display}"
    return f"{message}\n{tail}" if tail else message
