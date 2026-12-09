"""The single place that starts external processes.

argv lists only (never a shell), executables resolved to absolute paths, secrets passed via
stdin, inherited pipes (`fds`) or the per-call environment — never argv. Output is returned
raw to the caller but only ever logged / put into errors after `scrub`.

Commands that change something outside this process must say so (`mutating=True`): in plan
mode they are printed instead of executed, and tests assert that a second run issues none.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from homelab_bootstrap.console import log
from homelab_bootstrap.errors import CommandError
from homelab_bootstrap.redact import scrub

DEFAULT_TIMEOUT = 15 * 60
ERROR_TAIL_LINES = 15
FD_PLACEHOLDER = re.compile(r"\{fd:([a-z_]+)\}")


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str
    stderr: str
    stdout_bytes: bytes = b""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass(frozen=True)
class Call:
    tool: str
    args: tuple[str, ...]
    mutating: bool


@dataclass
class Runner:
    environ: Mapping[str, str]
    withheld: Collection[str] = ()
    plan_only: bool = False
    calls: list[Call] = field(default_factory=list[Call])

    def __post_init__(self) -> None:
        hidden = {name.upper() for name in self.withheld}
        self.environ = {k: v for k, v in self.environ.items() if k.upper() not in hidden}

    def which(self, tool: str) -> str | None:
        return shutil.which(tool, path=self.environ.get("PATH"))

    def executable(self, tool: str) -> str:
        path = self.which(tool)
        if path is None:
            raise CommandError(f"required tool not found on PATH: {tool}")
        return path

    def run(
        self,
        tool: str,
        *args: str,
        input_text: str | None = None,
        input_bytes: bytes | None = None,
        fds: Mapping[str, bytes] | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        check: bool = True,
        mutating: bool = False,
    ) -> Result:
        """Run to completion. `{fd:name}` in args becomes the inherited fd number of `fds[name]`."""
        self.calls.append(Call(tool, args, mutating))
        display = scrub(" ".join([tool, *args]))
        if mutating and self.plan_only:
            log.info("[plan] would run: %s", display)
            return Result(0, "", "")
        log.debug("$ %s", display)
        pipes: dict[str, tuple[int, int]] = {}
        try:
            for name in fds or {}:
                read_end, write_end = os.pipe()
                os.set_inheritable(read_end, True)
                pipes[name] = (read_end, write_end)
            resolved = [
                FD_PLACEHOLDER.sub(lambda m: str(pipes[m.group(1)][0]), arg) for arg in args
            ]
            for name, data in (fds or {}).items():
                os.write(pipes[name][1], data)  # small (a passphrase / key): fits the pipe buffer
                os.close(pipes[name][1])
            stdin = input_bytes if input_bytes is not None else (input_text or "").encode()
            try:
                completed = subprocess.run(  # noqa: PLW1510
                    [self.executable(tool), *resolved],
                    input=stdin,
                    capture_output=True,
                    cwd=cwd,
                    env={**self.environ, **(env or {})},
                    timeout=timeout,
                    pass_fds=tuple(read for read, _ in pipes.values()),
                )
            except subprocess.TimeoutExpired as error:
                raise CommandError(f"timed out after {timeout:g}s: {display}") from error
        finally:
            for read_end, write_end in pipes.values():
                for descriptor in (read_end, write_end):
                    with contextlib.suppress(OSError):
                        os.close(descriptor)
        result = Result(
            completed.returncode,
            completed.stdout.decode(errors="replace"),
            completed.stderr.decode(errors="replace"),
            completed.stdout,
        )
        if check and not result.ok:
            raise CommandError(failure(display, result))
        return result

    def run_attached(self, tool: str, *args: str) -> Result:
        """Run with the terminal attached (sudo/brew prompts, live output). No data is captured.

        Only for operator-approved local prerequisites (package installs): never given secrets.
        """
        self.calls.append(Call(tool, args, False))
        log.info("$ %s", " ".join([tool, *args]))
        completed = subprocess.run(
            [self.executable(tool), *args], env=dict(self.environ), check=False
        )
        return Result(completed.returncode, "", "")

    def pipe(
        self,
        producer: Sequence[str],
        consumer: Sequence[str],
        *,
        producer_env: Mapping[str, str] | None = None,
        consumer_env: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        mutating: bool = True,
    ) -> None:
        """producer | consumer, with the data never touching a disk or this process's memory."""
        self.calls.append(Call(consumer[0], tuple(consumer[1:]), mutating))
        display = scrub(f"{' '.join(producer)} | {' '.join(consumer)}")
        if mutating and self.plan_only:
            log.info("[plan] would run: %s", display)
            return
        log.debug("$ %s", display)
        left = subprocess.Popen(
            [self.executable(producer[0]), *producer[1:]],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**self.environ, **(producer_env or {})},
        )
        right = subprocess.Popen(
            [self.executable(consumer[0]), *consumer[1:]],
            stdin=left.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**self.environ, **(consumer_env or {})},
        )
        if left.stdout is not None:
            left.stdout.close()
        try:
            _, right_err = right.communicate(timeout=timeout)
            left_err = left.stderr.read() if left.stderr else b""
            left.wait(timeout=timeout)
        except subprocess.TimeoutExpired as error:
            left.kill()
            right.kill()
            raise CommandError(f"timed out after {timeout:g}s: {display}") from error
        for code, err in ((left.returncode, left_err), (right.returncode, right_err)):
            if code != 0:
                raise CommandError(failure(display, Result(code, "", err.decode(errors="replace"))))

    def popen(
        self, tool: str, *args: str, env: Mapping[str, str] | None = None
    ) -> subprocess.Popen[bytes]:
        """Start a long-running helper (ssh-agent); the caller must stop it."""
        log.debug("$ %s &", scrub(" ".join([tool, *args])))
        return subprocess.Popen(
            [self.executable(tool), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**self.environ, **(env or {})},
        )

    def mutating_calls(self) -> list[Call]:
        return [call for call in self.calls if call.mutating]


def failure(display: str, result: Result) -> str:
    """An error message that is safe to show: scrubbed, with only the output tail."""
    tail = "\n".join((result.stderr or result.stdout).strip().splitlines()[-ERROR_TAIL_LINES:])
    message = f"command failed (exit {result.returncode}): {display}"
    return scrub(f"{message}\n{tail}" if tail else message)
