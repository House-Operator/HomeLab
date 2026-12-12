"""Hardlink guard rails of the media stack chart (docs/media-architecture.md, section 4).

Sonarr/Radarr silently COPY instead of hardlinking when source and target are on different mounts. Every pod the chart ever
renders that touches the media volume is checked here, so a later app cannot reintroduce the bug.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART = Path(__file__).resolve().parents[3] / "k8s/apps/media/media-stack"
POD_KINDS = {"Pod", "Deployment", "StatefulSet", "DaemonSet", "Job", "ReplicaSet"}

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def render(*sets: str) -> list[dict[str, Any]]:
    args = ["helm", "template", "media-stack", str(CHART), "-n", "media-stack"]
    for item in sets:
        args += ["--set", item]
    out = subprocess.run(args, check=True, capture_output=True, text=True).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


def values() -> dict[str, Any]:
    return yaml.safe_load((CHART / "values.yaml").read_text())


def pod_specs(docs: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    found = []
    for doc in docs:
        name = f"{doc['kind']}/{doc['metadata']['name']}"
        if doc["kind"] == "CronJob":
            found.append((name, doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]))
        elif doc["kind"] in POD_KINDS:
            found.append((name, doc["spec"]["template"]["spec"] if doc["kind"] != "Pod" else doc["spec"]))
    return found


def media_pods(docs: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any], list[str]]]:
    claim = values()["media"]["claimName"]
    out = []
    for name, spec in pod_specs(docs):
        volumes = [v["name"] for v in spec.get("volumes", []) if v.get("persistentVolumeClaim", {}).get("claimName") == claim]
        if volumes:
            out.append((name, spec, volumes))
    return out


def test_the_volume_is_one_rwo_claim_on_the_media_class() -> None:
    docs = render()
    claim = values()["media"]["claimName"]
    (pvc,) = [d for d in docs if d["kind"] == "PersistentVolumeClaim" and d["metadata"]["name"] == claim]
    assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]  # RWOP would forbid a second pod on the node
    assert pvc["spec"]["storageClassName"] == "hdd-media"
    assert "Prune=false" in pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]


def test_there_is_at_least_one_pod_so_the_rules_below_are_not_vacuous() -> None:
    assert {n for n, _, _ in media_pods(render())} >= {
        "CronJob/media-selftest",
        "CronJob/hardlink-audit",
        "Deployment/sonarr",
        "Deployment/radarr",
    }


def mount_problems(name: str, spec: dict[str, Any], volume_names: list[str], mount_path: str) -> list[str]:
    problems = []
    if len(volume_names) != 1:
        problems.append(f"{name}: the media claim is declared as several volumes")
    for container in [*spec.get("containers", []), *spec.get("initContainers", [])]:
        where = f"{name}/{container['name']}"
        mounts = [m for m in container.get("volumeMounts", []) if m["name"] in volume_names]
        if len(mounts) > 1:
            problems.append(f"{where}: mounts the media volume more than once")
        for mount in mounts:
            if mount["mountPath"] != mount_path:
                problems.append(f"{where}: mounted at {mount['mountPath']}, not {mount_path}")
            if "subPath" in mount or "subPathExpr" in mount:
                problems.append(f"{where}: subPath is a separate bind mount, hardlinks fail with EXDEV")
        for mount in container.get("volumeMounts", []):
            if mount["mountPath"].startswith(mount_path.rstrip("/") + "/"):
                problems.append(f"{where}: {mount['mountPath']} is a second mount below {mount_path}")
    return problems


def test_every_pod_mounts_the_whole_volume_once_at_the_same_path_without_subpath() -> None:
    mount_path = values()["media"]["mountPath"]
    for name, spec, volume_names in media_pods(render()):
        assert mount_problems(name, spec, volume_names, mount_path) == []


@pytest.mark.parametrize(
    ("mounts", "expected"),
    [
        ([{"name": "data", "mountPath": "/data", "subPath": "torrents"}], "subPath"),
        ([{"name": "data", "mountPath": "/downloads"}], "not /data"),
        ([{"name": "data", "mountPath": "/data"}, {"name": "scratch", "mountPath": "/data/torrents"}], "second mount below"),
        ([{"name": "data", "mountPath": "/data"}, {"name": "data", "mountPath": "/data"}], "more than once"),
    ],
)
def test_the_check_catches_the_mistakes_that_make_the_arrs_copy(mounts: list[dict[str, str]], expected: str) -> None:
    spec = {"containers": [{"name": "sonarr", "volumeMounts": mounts}]}
    assert any(expected in problem for problem in mount_problems("Deployment/sonarr", spec, ["data"], "/data"))


def test_no_other_volume_can_hold_downloads_or_library() -> None:
    for name, spec, volume_names in media_pods(render()):
        for volume in spec.get("volumes", []):
            if volume["name"] in volume_names:
                continue
            kind = next(k for k in volume if k != "name")
            assert kind in {"emptyDir", "configMap", "secret", "projected"} or kind == "persistentVolumeClaim", (
                f"{name}: volume {volume['name']} is a {kind}"
            )
            claim = volume.get("persistentVolumeClaim", {}).get("claimName", "")
            assert not claim.startswith(("media", "download", "torrent", "library")), f"{name}: second media-like claim {claim}"


def test_every_pod_uses_one_identity_group_write_umask_and_the_media_node() -> None:
    v = values()
    for name, spec, _ in media_pods(render()):
        security = spec["securityContext"]
        assert (security["runAsUser"], security["runAsGroup"], security["fsGroup"]) == (v["identity"]["uid"],) + (v["identity"]["gid"],) * 2, name
        assert security["fsGroupChangePolicy"] == "OnRootMismatch", f"{name}: a recursive chown of the whole volume at every mount"
        assert security["runAsNonRoot"] is True, name
        assert spec["nodeSelector"] == v["placement"]["nodeSelector"], f"{name}: must run on the node that holds the volume"
        assert any(t.get("key") == "nvidia.com/gpu.present" for t in spec["tolerations"]), name
    assert v["identity"]["umask"] == "002"  # group-writable files: fs.protected_hardlinks=1 needs write access across users


def test_containers_are_hardened() -> None:
    for name, spec, _ in media_pods(render()):
        for container in spec["containers"]:
            sc = container["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True, f"{name}/{container['name']}"
            assert sc["capabilities"]["drop"] == ["ALL"], f"{name}/{container['name']}"
            assert "NET_ADMIN" not in sc["capabilities"].get("add", []), f"{name}: no VPN/NET_ADMIN in this namespace"


def test_namespace_enforces_baseline_not_privileged() -> None:
    (ns,) = [d for d in render() if d["kind"] == "Namespace"]
    assert ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "baseline"


# --- the arr apps (templates/arr.yaml) and FlareSolverr --------------------------------------------------------------------


def deployments(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "Deployment"}


def policies(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}


def test_only_the_apps_that_import_files_mount_the_media_volume() -> None:
    docs = render()
    mounting = {n.split("/")[1] for n, _, _ in media_pods(docs) if n.startswith("Deployment/")}
    expected = {name for name, app in values()["arr"].items() if app["media"]}
    assert mounting == expected == {"sonarr", "radarr"}  # Prowlarr and FlareSolverr never see the files


def test_arr_apps_never_run_twice_and_never_overlap_during_a_rollout() -> None:
    for name, dep in deployments(render()).items():
        assert dep["spec"]["replicas"] == 1, name
        assert dep["spec"]["strategy"]["type"] == "Recreate", f"{name}: RWO config volume and a single database writer"


def test_arr_apps_are_hardened_and_the_only_root_container_has_just_cap_chown() -> None:
    for name, dep in deployments(render()).items():
        spec = dep["spec"]["template"]["spec"]
        assert spec["securityContext"]["runAsNonRoot"] is True and spec["securityContext"]["runAsUser"] == values()["identity"]["uid"], name
        assert spec["automountServiceAccountToken"] is False, name
        for container in spec["containers"]:
            sc = container["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["capabilities"]["drop"] == ["ALL"], f"{name}/{container['name']}"
            assert "add" not in sc["capabilities"], f"{name}/{container['name']}"
            assert sc["readOnlyRootFilesystem"] is True, f"{name}/{container['name']}"
        for init in spec.get("initContainers", []):
            sc = init["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True, f"{name}/{init['name']}"
            if init["name"] == "copy-app":  # FlareSolverr: unprivileged copy of /app into an emptyDir
                assert name == "flaresolverr" and "add" not in sc["capabilities"], name
                assert sc["capabilities"]["drop"] == ["ALL"] and "runAsUser" not in sc, name
                continue
            assert init["name"] == "chown-run" and init["command"][0] == "chown", f"{name}: unexpected initContainer {init['name']}"
            assert sc["capabilities"] == {"drop": ["ALL"], "add": ["CHOWN"]}, f"{name}: the root init may hold CAP_CHOWN only"
            assert [m["mountPath"] for m in init["volumeMounts"]] == ["/run"], f"{name}: the root init may only touch /run"


def test_the_arrs_trust_authentik_for_the_ui_and_keep_the_api_behind_a_sealed_key() -> None:
    for name, app in values()["arr"].items():
        container = deployments(render())[name]["spec"]["template"]["spec"]["containers"][0]
        env = {e["name"]: e for e in container["env"]}
        prefix = app["envPrefix"]
        assert env[f"{prefix}__AUTH__METHOD"]["value"] == "External", name
        assert env[f"{prefix}__AUTH__REQUIRED"]["value"] == "Enabled", name
        key = env[f"{prefix}__AUTH__APIKEY"]["valueFrom"]["secretKeyRef"]
        assert (key["name"], key["key"]) == ("arr-api-keys", f"{prefix}_API_KEY"), name
        for var, item in env.items():
            if any(word in var for word in ("PASSWORD", "APIKEY", "SECRET")):
                assert "value" not in item, f"{name}: {var} must come from a Secret, not the manifest"


def test_the_arrs_use_the_postgres_roles_of_arr_db_and_not_sqlite() -> None:
    v = values()
    for name, app in v["arr"].items():
        container = deployments(render())[name]["spec"]["template"]["spec"]["containers"][0]
        env = {e["name"]: e for e in container["env"]}
        prefix = app["envPrefix"]
        assert env[f"{prefix}__POSTGRES__HOST"]["value"] == f"{v['db']['name']}-rw", name
        assert {env[f"{prefix}__POSTGRES__MAINDB"]["value"], env[f"{prefix}__POSTGRES__LOGDB"]["value"]} == set(v["db"]["roles"][app["db"]]), name
        for var in ("USER", "PASSWORD"):
            assert env[f"{prefix}__POSTGRES__{var}"]["valueFrom"]["secretKeyRef"]["name"] == f"arr-db-{app['db']}", name
        pod = deployments(render())[name]["spec"]["template"]["metadata"]["labels"]
        assert pod[v["db"]["clientLabel"]] == "true", f"{name}: without the label the arr-db NetworkPolicy drops its connections"


def test_every_ui_admits_only_the_authentik_proxy_plus_the_listed_peers() -> None:
    v = values()
    docs = render()
    for name, app in {**v["arr"], "flaresolverr": v["flaresolverr"]}.items():
        rules = policies(docs)[name]["spec"]["ingress"]
        sources = [source for rule in rules for source in rule["from"]]
        assert all("ipBlock" not in source for source in sources), f"{name}: no CIDR rules"
        peers = [s for s in sources if "namespaceSelector" not in s]
        assert all(s["podSelector"]["matchExpressions"][0]["values"] == app["allowFrom"] for s in peers), name
        if name == "flaresolverr":
            assert len(sources) == 1 and app["allowFrom"] == ["prowlarr"]  # only Prowlarr; not even the proxy
            continue
        (sso,) = [s for s in sources if "namespaceSelector" in s]
        assert sso["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == v["sso"]["namespace"], name
        assert sso["podSelector"]["matchLabels"] == v["sso"]["podLabels"], f"{name}: any pod of the SSO namespace would bypass the login"
        assert name not in app["allowFrom"]


def test_every_image_is_pinned_by_digest_with_its_renovate_comment() -> None:
    text = (CHART / "values.yaml").read_text().splitlines()
    for index, line in enumerate(text):
        if line.strip().startswith("tag:"):
            assert "@sha256:" in line, f"values.yaml:{index + 1} is not pinned by digest"
            if index and "renovate:" not in text[index - 1] and "curl" not in "\n".join(text[max(0, index - 3) : index]):
                raise AssertionError(f"values.yaml:{index + 1}: the `# renovate:` comment must sit on the line above `tag:`")


def test_every_arr_ui_has_an_sso_tool_and_the_upstream_matches_its_service() -> None:
    root = CHART.parents[3]
    tools = yaml.safe_load((root / "access/access.yaml").read_text())["systems"]["tools"]
    for name, app in values()["arr"].items():
        assert tools[name]["upstream"] == f"http://{name}.media-stack.svc.cluster.local:{app['port']}", name
        assert tools[name]["teams"] == ["admins"], f"{name}: no read-only mode, so admins only"
        route = yaml.safe_load((CHART / f"templates/httproute-{name}.yaml").read_text())
        assert route["spec"]["hostnames"] == [tools[name]["host"]], name
