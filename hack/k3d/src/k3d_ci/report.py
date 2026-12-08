"""Rendering: the markdown job summary and plain-text tables for diagnostics."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime

from kubernetes import client

from k3d_ci.argocd import AppStatus, LiveApplication
from k3d_ci.validate import ValidationReport

EMPTY_CELL = "—"
EPOCH = datetime.fromtimestamp(0, UTC)
AGE_UNITS = (("d", 86_400), ("h", 3_600), ("m", 60))


def render_summary(report: ValidationReport) -> str:
    """The job summary, rendered from the same snapshot the verdict used."""
    overall = "✅ PASSED" if report.passed else "❌ FAILED"
    counts = " • ".join(
        (
            f"Mirror: `{report.ci_ref}`",
            f"expected **{len(report.expected)}**",
            f"gated **{len(report.gated)}**",
            f"allowlisted **{len(report.not_gated)}**",
            f"overall **{overall}**",
        )
    )
    lines = ["## k3d-validate — ArgoCD sync of the mocked prod replica", "", counts, ""]
    if report.missing:
        lines += ["### ❌ Applications defined in the repo but never created"]
        lines += [f"- `{name}`" for name in report.missing] + [""]
    if report.unexpected:
        lines += ["### ❌ Applications created but not defined in any `application*.yaml`"]
        lines += [f"- `{name}`" for name in report.unexpected] + [""]
    lines += [
        "### Gated applications (Synced + Healthy, no *Error condition, last operation Succeeded)",
        "| Application | Sync | Health | Last operation | Error conditions | Result |",
        "|---|---|---|---|---|---|",
        *(_status_row(name, status, gated=True) for name, status in sorted(report.gated.items())),
        "",
        "### Allowlisted — `expect: degraded`, not gated (hardware/external deps)",
        "| Application | Sync | Health | Last operation | Error conditions |",
        "|---|---|---|---|---|",
        *(
            _status_row(name, status, gated=False)
            for name, status in sorted(report.not_gated.items())
        ),
        "",
        "### Smoke tests (advisory — HTTP reachability via port-forward)",
        "| Service | Path | Result |",
        "|---|---|---|",
        *(
            f"| `{result.check.name}` | `{result.check.path}` | "
            f"{f'✅ {result.status}' if result.passed else '⚠️ unreachable'} |"
            for result in report.smoke
        ),
    ]
    return "\n".join(lines) + "\n"


def _status_row(name: str, status: AppStatus, *, gated: bool) -> str:
    cells = [
        f"`{name}`",
        status.sync,
        status.health,
        status.phase or EMPTY_CELL,
        " ".join(status.error_conditions) or EMPTY_CELL,
    ]
    if gated:
        cells.append("✅ pass" if status.passes else "❌ FAIL")
    return "| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |"


def format_table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """Column-aligned plain text, like kubectl's tables."""
    table = [list(headers), *(list(row) for row in rows)]
    widths = [max(len(row[column]) for row in table) for column in range(len(headers))]
    return "\n".join(
        "   ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in table
    )


def age(timestamp: datetime | None, now: datetime) -> str:
    if timestamp is None:
        return "<unknown>"
    seconds = max(int((now - timestamp).total_seconds()), 0)
    for unit, size in AGE_UNITS:
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def applications_table(applications: Iterable[LiveApplication]) -> str:
    return format_table(
        ("NAME", "SYNC", "HEALTH", "OPERATION", "ERRORS", "EXPECT"),
        (
            (
                app.name,
                app.status.sync,
                app.status.health,
                app.status.phase or "-",
                " ".join(app.status.error_conditions) or "-",
                app.expectation or "-",
            )
            for app in applications
        ),
    )


def pod_status(pod: client.V1Pod) -> str:
    """Roughly kubectl's STATUS column: the most specific container waiting/terminated reason."""
    if pod.metadata and pod.metadata.deletion_timestamp:
        return "Terminating"
    if pod.status is None:
        return "Unknown"
    reason = pod.status.reason or pod.status.phase or "Unknown"
    for container in pod.status.container_statuses or []:
        state = container.state
        if state and state.waiting and state.waiting.reason:
            reason = state.waiting.reason
        elif state and state.terminated and state.terminated.reason:
            reason = state.terminated.reason
    return reason


def pods_table(pods: Iterable[client.V1Pod], *, unhealthy_only: bool, now: datetime) -> str:
    rows: list[tuple[str, ...]] = []
    for pod in pods:
        status = pod_status(pod)
        if unhealthy_only and status in {"Running", "Completed"}:
            continue
        containers = (pod.status.container_statuses if pod.status else None) or []
        metadata = pod.metadata
        rows.append(
            (
                (metadata.namespace if metadata else None) or "",
                (metadata.name if metadata else None) or "",
                f"{sum(c.ready for c in containers)}/{len(containers)}",
                status,
                str(sum(c.restart_count for c in containers)),
                age(metadata.creation_timestamp if metadata else None, now),
                (pod.spec.node_name if pod.spec else None) or "",
            )
        )
    headers = ("NAMESPACE", "NAME", "READY", "STATUS", "RESTARTS", "AGE", "NODE")
    return format_table(headers, rows)


def _event_time(event: client.CoreV1Event) -> datetime:
    return event.last_timestamp or event.event_time or event.first_timestamp or EPOCH


def events_table(
    events: Iterable[client.CoreV1Event], *, now: datetime, limit: int | None = None
) -> str:
    """Events oldest first (like `--sort-by=.lastTimestamp`), optionally only the last `limit`."""
    ordered = sorted(events, key=_event_time)
    if limit is not None:
        ordered = ordered[-limit:]
    rows = [
        (
            event.metadata.namespace or "",
            age(_event_time(event), now),
            event.type or "",
            event.reason or "",
            f"{(event.involved_object.kind or '').lower()}/{event.involved_object.name or ''}",
            (event.message or "").replace("\n", " "),
        )
        for event in ordered
    ]
    return format_table(("NAMESPACE", "LAST SEEN", "TYPE", "REASON", "OBJECT", "MESSAGE"), rows)
