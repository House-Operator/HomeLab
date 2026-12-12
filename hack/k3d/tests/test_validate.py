from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from k3d_ci.argocd import AppStatus
from k3d_ci.config import ValidateTimings
from k3d_ci.errors import ClusterError
from k3d_ci.report import render_summary
from k3d_ci.repository import HomelabRepository
from k3d_ci.smoke import DEFAULT_SMOKE_CHECKS, SmokeCheck, SmokeResult
from k3d_ci.validate import ValidationReport, Validator
from k3d_ci.yamlio import YamlMapping, get_in, load_documents

from .conftest import homelab_tree

TIMINGS = ValidateTimings(appear_timeout=60, health_timeout=60, stable_polls=2, poll_interval=10)


def app(name: str, sync: str = "Synced", health: str = "Healthy", expect: str = "") -> YamlMapping:
    annotations = {"k3d-validate.homelab/expect": expect} if expect else {}
    return {
        "metadata": {"name": name, "annotations": annotations},
        "status": {"sync": {"status": sync}, "health": {"status": health}},
    }


HEALTHY = [app("root"), app("dex"), app("frigate", health="Degraded", expect="degraded")]


class ScriptedApplications:
    """Returns one scripted snapshot per poll; the last one repeats."""

    def __init__(self, *snapshots: list[YamlMapping] | ClusterError) -> None:
        self._snapshots = list(snapshots)

    def list_applications(self, namespace: str) -> list[YamlMapping]:
        snapshot = self._snapshots.pop(0) if len(self._snapshots) > 1 else self._snapshots[0]
        if isinstance(snapshot, ClusterError):
            raise snapshot
        return snapshot


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def validate(tmp_path: Path, applications: ScriptedApplications) -> ValidationReport:
    clock = FakeClock()
    return Validator(
        applications=applications,
        repository=HomelabRepository(homelab_tree(tmp_path)),
        smoke_tester=None,
        timings=TIMINGS,
        ci_ref="ci/k3d/1-1-1",
        clock=clock,
        sleep=clock.sleep,
    ).run()


def test_converged_stack_passes_and_degraded_apps_are_not_gated(tmp_path: Path) -> None:
    report = validate(tmp_path, ScriptedApplications(HEALTHY))
    assert report.passed
    assert report.expected == ("dex", "frigate")
    assert set(report.gated) == {"root", "dex"}
    assert set(report.not_gated) == {"frigate"}


def test_missing_children_fail_after_the_timeout(tmp_path: Path) -> None:
    report = validate(tmp_path, ScriptedApplications([app("root"), app("dex")]))
    assert not report.passed
    assert report.missing == ("frigate",)


def test_unexpected_children_fail(tmp_path: Path) -> None:
    report = validate(tmp_path, ScriptedApplications([*HEALTHY, app("stray")]))
    assert report.unexpected == ("stray",)
    assert not report.passed


def test_a_flapping_app_must_pass_consecutive_polls(tmp_path: Path) -> None:
    flapping = [app("root"), app("dex", sync="OutOfSync"), HEALTHY[2]]
    # appear, unexpected and classify read 3 snapshots; then health: pass, fail, pass, pass.
    snapshots = ScriptedApplications(HEALTHY, HEALTHY, HEALTHY, HEALTHY, flapping, HEALTHY)
    assert validate(tmp_path, snapshots).passed


def test_a_never_healthy_app_times_out(tmp_path: Path) -> None:
    stuck = [app("root"), app("dex", health="Progressing"), HEALTHY[2]]
    report = validate(tmp_path, ScriptedApplications(stuck))
    assert not report.passed
    assert not report.gated["dex"].passes


def test_api_errors_count_as_nothing_found(tmp_path: Path) -> None:
    report = validate(tmp_path, ScriptedApplications(ClusterError("down")))
    assert not report.passed
    assert report.missing == ("dex", "frigate")


def _rows(markdown: str) -> Iterator[str]:
    return (line for line in markdown.splitlines() if line.startswith("| `"))


def test_summary_renders_the_verdict_snapshot() -> None:
    report = ValidationReport(
        ci_ref="ci/k3d/1-1-1",
        expected=("dex",),
        missing=("gone",),
        unexpected=(),
        gated={"dex": AppStatus("Synced", "Healthy"), "root": AppStatus("Synced", "Degraded")},
        not_gated={"frigate": AppStatus("Synced", "Degraded")},
        smoke=(SmokeResult(SmokeCheck("argocd", "argocd", "argocd-server", 80, "/healthz"), 200),),
        failures=("x",),
    )
    markdown = render_summary(report)
    assert "overall **❌ FAILED**" in markdown
    assert "- `gone`" in markdown
    assert list(_rows(markdown)) == [
        "| `dex` | Synced | Healthy | — | — | ✅ pass |",
        "| `root` | Synced | Degraded | — | — | ❌ FAIL |",
        "| `frigate` | Synced | Degraded | — | — |",
        "| `argocd` | `/healthz` | ✅ 200 |",
    ]


REPO_ROOT = Path(__file__).resolve().parents[3]
# smoke check name -> (local chart directory, Service template that must define it)
LOCAL_CHART_SMOKE = {
    "home-assistant": ("k8s/apps/home/home-assistant", "templates/service.yaml"),
    "code-server": ("k8s/apps/home/home-assistant", "templates/service.yaml"),
    "esphome": ("k8s/apps/home/esphome", "templates/service.yaml"),
    "mqtt-explorer": ("k8s/apps/home/mqtt-explorer", "templates/service.yaml"),
}


def test_smoke_check_names_are_unique() -> None:
    names = [check.name for check in DEFAULT_SMOKE_CHECKS]
    assert len(names) == len(set(names))


def test_every_local_chart_service_has_a_smoke_check() -> None:
    covered = {c.name for c in DEFAULT_SMOKE_CHECKS if c.name in LOCAL_CHART_SMOKE}
    assert covered == set(LOCAL_CHART_SMOKE)


def test_smoke_check_namespaces_match_the_applications() -> None:
    """Each local chart's Application deploys to the namespace its smoke check forwards into."""
    by_name = {check.name: check for check in DEFAULT_SMOKE_CHECKS}
    for name, (chart, _template) in LOCAL_CHART_SMOKE.items():
        application = load_documents(REPO_ROOT / chart / "application.yaml")[0]
        namespace = get_in(application, "spec", "destination", "namespace")
        assert by_name[name].namespace == namespace, name


def test_haos_smoke_checks_match_the_chart_services() -> None:
    by_name = {check.name: check for check in DEFAULT_SMOKE_CHECKS}
    for name, (chart, template) in LOCAL_CHART_SMOKE.items():
        check = by_name[name]
        service = (REPO_ROOT / chart / template).read_text()
        assert f"name: {check.service}\n" in service, f"{name}: Service {check.service} missing"
        assert f"port: {check.port}\n" in service, f"{name}: port {check.port} missing"


def test_authentik_smoke_check_matches_the_application() -> None:
    """The upstream chart names its Service <release>-server, in the Application's namespace."""
    application = load_documents(REPO_ROOT / "k8s/apps/auth/authentik/application.yaml")[0]
    release = get_in(application, "spec", "sources")[0]["helm"]["releaseName"]
    check = next(c for c in DEFAULT_SMOKE_CHECKS if c.name == "authentik")
    assert (check.namespace, check.service) == (
        get_in(application, "spec", "destination", "namespace"),
        f"{release}-server",
    )
    assert check.port == 80  # chart default server.service.servicePortHttp
