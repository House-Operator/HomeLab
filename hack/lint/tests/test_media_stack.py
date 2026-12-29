"""Hardlink guard rails of the media stack chart (docs/media-architecture.md, section 4).

Sonarr/Radarr silently COPY instead of hardlinking when source and target are on different mounts. Every pod the chart ever
renders that touches the media volume is checked here, so a later app cannot reintroduce the bug.
"""

from __future__ import annotations

import json
import re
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


def test_the_volume_is_one_rwx_claim_on_the_static_nfs_volume() -> None:
    docs = render()
    claim = values()["media"]["claimName"]
    (pvc,) = [d for d in docs if d["kind"] == "PersistentVolumeClaim" and d["metadata"]["name"] == claim]
    assert pvc["spec"]["accessModes"] == ["ReadWriteMany"]
    assert pvc["spec"]["storageClassName"] == "" and pvc["spec"]["volumeName"] == values()["media"]["pvName"]
    (pv,) = [d for d in docs if d["kind"] == "PersistentVolume"]
    assert pv["spec"]["csi"]["driver"] == "nfs.csi.k8s.io" and pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
    assert pv["spec"]["claimRef"]["name"] == claim and pv["spec"]["accessModes"] == ["ReadWriteMany"]
    assert "Prune=false" in pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]


def test_there_is_at_least_one_pod_so_the_rules_below_are_not_vacuous() -> None:
    assert {n for n, _, _ in media_pods(render())} >= {
        "CronJob/media-selftest",
        "CronJob/hardlink-audit",
        "Deployment/sonarr",
        "Deployment/radarr",
        "Deployment/qbittorrent",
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


def test_every_pod_uses_one_identity_group_write_umask() -> None:
    v = values()
    for name, spec, _ in media_pods(render()):
        security = spec["securityContext"]
        assert (security["runAsUser"], security["runAsGroup"], security["fsGroup"]) == (v["identity"]["uid"],) + (v["identity"]["gid"],) * 2, name
        assert security["fsGroupChangePolicy"] == "OnRootMismatch", f"{name}: a recursive chown of the whole volume at every mount"
        assert security["runAsNonRoot"] is True, name
    assert v["identity"]["umask"] == "002"  # group-writable files: fs.protected_hardlinks=1 needs write access across users


def test_only_jellyfin_is_pinned_to_the_gpu_node_everything_else_runs_on_the_workers() -> None:
    """The media volume is RWX NFS: no app needs a particular node for it. Only the GPU transcoder does."""
    docs = render()
    selector = values()["placement"]["nodeSelector"]
    off = set(values()["placement"]["offGpu"])
    pinned = {name for name, spec in pod_specs(docs) if spec.get("nodeSelector") == selector}
    assert pinned == {"Deployment/jellyfin"}, f"{pinned}: only Jellyfin needs the GPU node"
    for name, spec in pod_specs(docs):
        app = name.split("/")[1]
        if app in off:
            assert "nodeSelector" not in spec and not any(t.get("key") == "nvidia.com/gpu.present" for t in spec.get("tolerations", [])), name
    present = {n.split("/")[1] for n, _ in pod_specs(docs)}
    assert off <= present, f"{off - present}: not a workload of this chart"
    assert present - off == {"jellyfin"}, f"{present - off - {'jellyfin'}}: neither pinned nor listed in placement.offGpu"


def test_flaresolverr_replicas_are_spread_over_the_workers() -> None:
    spec = deployments(render())["flaresolverr"]["spec"]["template"]["spec"]
    (rule,) = spec["topologySpreadConstraints"]
    assert (rule["topologyKey"], rule["whenUnsatisfiable"], rule["maxSkew"]) == ("kubernetes.io/hostname", "DoNotSchedule", 1)
    assert rule["nodeTaintsPolicy"] == "Honor"  # else the tainted control plane / GPU node (0 pods) make any second pod on a worker a skew violation
    assert rule["labelSelector"]["matchLabels"] == {"app": "flaresolverr"}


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
    expected = {name for name, app in values()["arr"].items() if app["media"]} | {"qbittorrent", "bazarr", "jellyfin"}
    # Bazarr writes subtitles next to the videos, Jellyfin only plays them; Prowlarr, FlareSolverr, Seerr never see the files
    assert mounting == expected == {"sonarr", "radarr", "qbittorrent", "bazarr", "jellyfin"}


def test_arr_apps_never_run_twice_and_never_overlap_during_a_rollout() -> None:
    for name, dep in deployments(render()).items():
        if name == "flaresolverr":  # no volume, no state: a pool (test_flaresolverr_runs_two_pods...)
            continue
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
            if init["name"] in {"copy-app", "seed-config", "web-icons"}:  # unprivileged helpers: copy /app (FlareSolverr), seed qBittorrent.conf / Bazarr config.yaml, Jellyfin web client + our icons
                assert name in {"flaresolverr", "qbittorrent", "bazarr", "jellyfin"} and "add" not in sc["capabilities"], name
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
    for name, app in {**v["arr"], "flaresolverr": v["flaresolverr"], "bazarr": v["bazarr"]}.items():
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
    bazarr = values()["bazarr"]
    assert tools["bazarr"]["upstream"] == f"http://bazarr.media-stack.svc.cluster.local:{bazarr['port']}"
    assert tools["bazarr"]["teams"] == ["admins"]
    route = yaml.safe_load((CHART / "templates/httproute-bazarr.yaml").read_text())
    assert route["spec"]["hostnames"] == [tools["bazarr"]["host"]]


# --- qBittorrent: no VPN, so what it can reach is limited instead -------------------------------------------------------------


def qbittorrent_policy() -> dict[str, Any]:
    return policies(render())["qbittorrent"]


def test_qbittorrent_egress_is_dns_plus_the_public_internet_only() -> None:
    spec = qbittorrent_policy()["spec"]
    assert set(spec["policyTypes"]) == {"Ingress", "Egress"}
    dns, internet = spec["egress"]  # exactly two rules: anything else is a new hole
    assert dns["to"][0]["podSelector"]["matchLabels"] == {"k8s-app": "kube-dns"}
    assert {p["port"] for p in dns["ports"]} == {53}
    block = internet["to"][0]["ipBlock"]
    assert block["cidr"] == "0.0.0.0/0" and "ports" not in internet
    for private in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8", "100.64.0.0/10"):
        assert private in block["except"], f"qBittorrent could reach {private} (LAN, nodes, pods, services or metadata)"


def test_the_password_less_whitelist_is_exactly_the_pod_network_and_ingress_is_gated() -> None:
    v = values()
    seed = next(d for d in render() if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "qbittorrent-seed")
    assert f"WebUI\\AuthSubnetWhitelist={v['qbittorrent']['podNetwork']}" in seed["data"]["qBittorrent.conf"]
    # the whitelist is only acceptable because only these callers can connect
    sources = [s for rule in qbittorrent_policy()["spec"]["ingress"] for s in rule["from"]]
    peers = [s for s in sources if "namespaceSelector" not in s]
    assert [s["podSelector"]["matchExpressions"][0]["values"] for s in peers] == [["sonarr", "radarr", "arr-bootstrap", "qbittorrent-exporter", "cleanuparr", "maintainerr"]]  # the metrics exporter reads the API; Cleanuparr and Maintainerr remove torrents
    (sso,) = [s for s in sources if "namespaceSelector" in s]
    assert sso["podSelector"]["matchLabels"] == v["sso"]["podLabels"]
    assert all("ipBlock" not in s for s in sources)


def test_qbittorrent_saves_where_the_arrs_look_and_never_moves_completed_files() -> None:
    prefs = values()["bootstrap"]["qbittorrent"]["preferences"]
    assert prefs["save_path"] == f"{values()['media']['mountPath']}/torrents"
    assert prefs["temp_path_enabled"] is False  # an incomplete folder would make completion a move
    assert prefs["auto_tmm_enabled"] is True and prefs["torrent_content_layout"] == "Original"


# --- arr-bootstrap ----------------------------------------------------------------------------------------------------------


def bootstrap_config() -> dict[str, Any]:
    import json

    cm = next(d for d in render() if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")
    return json.loads(cm["data"]["bootstrap.json"])


def test_bootstrap_paths_agree_with_the_volume_layout() -> None:
    cfg, v = bootstrap_config(), values()
    root = v["media"]["mountPath"]
    assert cfg["qbittorrent"]["categories"] == {"tv": f"{root}/torrents/tv", "movies": f"{root}/torrents/movies"}
    assert cfg["sonarr"]["rootFolders"] == [f"{root}/media/tv"] and cfg["radarr"]["rootFolders"] == [f"{root}/media/movies"]
    assert {f"{root}/{p}" for p in v["layout"]} >= {*cfg["qbittorrent"]["categories"].values(), *cfg["sonarr"]["rootFolders"], *cfg["radarr"]["rootFolders"]}
    for app in ("sonarr", "radarr"):
        assert cfg[app]["mediaManagement"]["copyUsingHardlinks"] is True, f"{app}: hardlinks must never be switched off"
        assert cfg[app]["downloadClient"]["host"] == "qbittorrent"
    assert cfg["sonarr"]["downloadClient"]["category"] == "tv" and cfg["radarr"]["downloadClient"]["category"] == "movies"
    assert cfg["sonarr"]["downloadClient"]["removeCompleted"] is False  # removing would delete what is still seeding/hardlinked


def test_bootstrap_job_gets_keys_from_the_secret_and_the_apps_let_it_in() -> None:
    docs = render()
    job = next(d for d in docs if d["kind"] == "CronJob" and d["metadata"]["name"] == "arr-bootstrap")
    spec = job["spec"]["jobTemplate"]["spec"]["template"]
    env = {e["name"]: e for e in spec["spec"]["containers"][0]["env"]}
    for app in ("SONARR", "RADARR", "PROWLARR"):
        ref = env[f"{app}_API_KEY"]["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"]) == ("arr-api-keys", f"{app}_API_KEY")
    assert spec["metadata"]["labels"]["app"] == "arr-bootstrap"
    for app in ("sonarr", "radarr", "prowlarr", "qbittorrent", "bazarr"):
        allowed = values()["arr"][app]["allowFrom"] if app in values()["arr"] else values()[app]["allowFrom"]
        assert "arr-bootstrap" in allowed, f"{app}: the NetworkPolicy would block the bootstrap job"



def test_every_pod_template_image_is_pinned() -> None:
    for name, spec in pod_specs(render()):
        for container in [*spec["containers"], *spec.get("initContainers", [])]:
            assert "@sha256:" in container["image"], f"{name}/{container['name']}: {container['image']} is not pinned by digest"


# --- Bazarr (subtitles), Configarr (profiles / custom formats) and the owner's accounts ------------------------------------------


def test_bazarr_and_configarr_may_call_the_arrs_and_nothing_else_may() -> None:
    arr = values()["arr"]
    for app in ("sonarr", "radarr"):
        assert {"bazarr", "configarr"} <= set(arr[app]["allowFrom"]), f"{app}: Bazarr/Configarr would be blocked by the NetworkPolicy"
    assert "bazarr" not in arr["prowlarr"]["allowFrom"] and "configarr" not in arr["prowlarr"]["allowFrom"]


def test_bazarr_seeds_the_api_key_from_the_secret_and_its_config_is_not_in_git() -> None:
    docs = render()
    seed = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "bazarr-seed")
    assert "__BAZARR_API_KEY__" in seed["data"]["config.yaml"] and "apikey: __BAZARR_API_KEY__" in seed["data"]["config.yaml"]
    spec = deployments(docs)["bazarr"]["spec"]["template"]["spec"]
    init = {i["name"]: i for i in spec["initContainers"]}
    ref = next(e for e in init["seed-config"]["env"] if e["name"] == "BAZARR_API_KEY")["valueFrom"]["secretKeyRef"]
    assert (ref["name"], ref["key"]) == ("arr-api-keys", "BAZARR_API_KEY")


def configarr() -> tuple[dict[str, Any], dict[str, Any]]:
    docs = render()
    cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "configarr")
    text = cm["data"]["config.yml"].replace("!env ", "")
    job = next(d for d in docs if d["kind"] == "CronJob" and d["metadata"]["name"] == "configarr")
    return yaml.safe_load(text), job


def test_configarr_language_tiers_bulgarian_only_then_dual_then_english_then_original() -> None:
    """Tiers, best first: (1) Bulgarian audio only, (2) dual EN+BG, (3) English only, (4) original audio. Each tier's WORST release must beat the
    BEST release of the tier below, whatever the quality, so the language decides before the quality does (SD Bulgarian beats HD English)."""
    config, job = configarr()
    cf = values()["configarr"]
    bg = cf["bulgarian"]
    original, english, dual, bulgarian_only = 0, bg["englishScore"], bg["dualScore"], bg["bulgarianOnlyScore"]
    q = bg["qualityScoreMax"]
    assert q >= 1800 + 100 + max(cf["anyQuality"]["resolutionScores"].values()), "TRaSH's best group tier + group bonuses + the 1080p bonus"
    assert original + q < english, "English > original audio"
    assert english + q < dual, "dual > English only"
    assert dual + q < bulgarian_only, "Bulgarian only > dual"
    assert bulgarian_only + q < 10000, "TRaSH's -10000 formats must still beat the best language bonus"
    assert bulgarian_only + q < bg["upgradeUntilScore"], "the best release is still below the upgrade cap"
    for app in ("sonarr", "radarr"):
        defs = {d["trash_id"]: d for d in config["customFormatDefinitions"] if d["trash_id"].endswith(f"-{app}")}
        assert {f"homelab-{n}-{app}" for n in ("bg-only", "dual-audio", "dual-tag", "english-audio")} <= set(defs)
        assert f"homelab-bg-audio-{app}" not in defs, "the stacking 'BG Audio' +500 is gone: tiers are exclusive"
        bulgarian = cf[app]["languageId"]
        langs = lambda d: [(s["fields"]["value"], s["negate"]) for s in d["specifications"] if s["implementation"] == "LanguageSpecification"]  # noqa: E731
        titles = lambda d: [(s["fields"]["value"], s["negate"]) for s in d["specifications"] if s["implementation"] == "ReleaseTitleSpecification"]  # noqa: E731
        # exclusive: Bulgarian only = BG, NOT English, NO dual tag; dual = BG + EN, or BG + tag + NOT English; English = EN, NOT BG
        assert langs(defs[f"homelab-bg-only-{app}"]) == [(bulgarian, False), (1, True)] and titles(defs[f"homelab-bg-only-{app}"]) == [(bg["dualTagRegex"], True)]
        assert langs(defs[f"homelab-dual-audio-{app}"]) == [(1, False), (bulgarian, False)]
        assert langs(defs[f"homelab-dual-tag-{app}"]) == [(bulgarian, False), (1, True)] and titles(defs[f"homelab-dual-tag-{app}"]) == [(bg["dualTagRegex"], False)]
        assert langs(defs[f"homelab-english-audio-{app}"]) == [(1, False), (bulgarian, True)]
        assigned = {tid: s["assign_scores_to"][0]["score"] for s in config[app]["main"]["custom_formats"] for tid in s["trash_ids"]}
        assert assigned[f"homelab-bg-only-{app}"] == bulgarian_only
        assert assigned[f"homelab-dual-audio-{app}"] == assigned[f"homelab-dual-tag-{app}"] == dual
        assert assigned[f"homelab-english-audio-{app}"] == english
        assert f"homelab-bg-audio-{app}" not in assigned
        assert [p["upgrade"]["until_score"] for p in config[app]["main"]["quality_profiles"]] == [bg["upgradeUntilScore"]]
    assert job["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]["app"] == "configarr"
    assert job["spec"]["concurrencyPolicy"] == "Forbid"


def test_sonarr_and_radarr_get_identical_language_tiers() -> None:
    config, _ = configarr()
    tiers = {}
    for app in ("sonarr", "radarr"):
        assigned = {tid.removesuffix(f"-{app}"): s["assign_scores_to"][0]["score"] for s in config[app]["main"]["custom_formats"] for tid in s["trash_ids"] if tid.startswith("homelab-")}
        tiers[app] = {k: v for k, v in assigned.items() if k.startswith(("homelab-bg-only", "homelab-dual", "homelab-english", "homelab-foreign", "homelab-sd-only"))}
    assert tiers["sonarr"] == tiers["radarr"] and len(tiers["sonarr"]) == 6


def test_only_english_bulgarian_and_original_language_audio_can_be_downloaded() -> None:
    """The open indexers include Russian/Chinese/Korean/French trackers; a dub in another language must score below the profile minimum."""
    fa = values()["configarr"]["foreignAudio"]
    config, _ = configarr()
    for app in ("sonarr", "radarr"):
        (fmt,) = [d for d in config["customFormatDefinitions"] if d["trash_id"] == f"homelab-foreign-audio-{app}"]
        specs = fmt["specifications"]
        assert all(s["implementation"] == "LanguageSpecification" and s["negate"] and s["required"] for s in specs), "ANDed negations: none of the allowed languages is present"
        bulgarian = values()["configarr"][app]["languageId"]
        assert [s["fields"]["value"] for s in specs] == [1, bulgarian] + ([-2] if fa["allowOriginalLanguage"] else [])  # English, Bulgarian, (Original = -2)
        (assigned,) = [s for s in config[app]["main"]["custom_formats"] if s["trash_ids"] == [f"homelab-foreign-audio-{app}"]]
        score = assigned["assign_scores_to"][0]["score"]
        assert score == fa["blockScore"] and score + values()["configarr"]["bulgarian"]["bulgarianOnlyScore"] + values()["configarr"]["bulgarian"]["qualityScoreMax"] < 0, "no bonus can lift it over the minimum"
        assert [p["min_format_score"] for p in config[app]["main"]["quality_profiles"]] == [0] and fa["blockScore"] < 0


def test_every_quality_sits_in_one_group_so_the_language_score_decides_not_the_quality_rank() -> None:
    """Sonarr/Radarr rank by quality BEFORE custom-format score: with separate qualities an English WEB 1080p always beat a
    Bulgarian-audio HDTV/SDTV upload (p2pbg) and the language order never applied. One group ranks them equal."""
    config, _ = configarr()
    aq = values()["configarr"]["anyQuality"]
    bg = values()["configarr"]["bulgarian"]
    # HD stays ahead of SD within one language, yet any Bulgarian bonus outranks the biggest resolution bonus
    assert 0 < min(aq["resolutionScores"].values()) <= max(aq["resolutionScores"].values()) < bg["englishScore"]
    for app in ("sonarr", "radarr"):
        (profile,) = config[app]["main"]["quality_profiles"]
        assert profile["name"] == values()["configarr"][app]["profile"]
        (group,) = profile["qualities"]
        assert group["name"] == aq["group"] == profile["upgrade"]["until_quality"]
        assert {"SDTV", "HDTV-1080p", "HDTV-720p"} <= set(group["qualities"])
        assert not {"CAM", "TELESYNC", "TELECINE", "WORKPRINT", "DVDSCR", "REGIONAL", "BR-DISK", "Raw-HD", "Unknown"} & set(group["qualities"])
        assert profile["min_format_score"] == 0 and profile["upgrade"]["until_score"] == bg["upgradeUntilScore"]  # TRaSH's -10000 formats still block
        assigned = {tid for s in config[app]["main"]["custom_formats"] for tid in s["trash_ids"]}
        assert {f"homelab-res-{r}-{app}" for r in aq["resolutionScores"]} <= assigned
        # standard definition only for Bulgarian-audio releases: SD AND NOT Bulgarian, scored below the profile minimum
        sd = next(d for d in config["customFormatDefinitions"] if d["trash_id"] == f"homelab-sd-only-bg-{app}")
        resolutions = {s["fields"]["value"] for s in sd["specifications"] if s["implementation"] == "ResolutionSpecification"}
        assert resolutions == set(aq["sdResolutions"]) and max(resolutions) < 720
        (not_bg,) = [s for s in sd["specifications"] if s["implementation"] == "LanguageSpecification"]
        assert not_bg["negate"] and not_bg["required"]
        score = next(c["assign_scores_to"][0]["score"] for c in config[app]["main"]["custom_formats"] if c["trash_ids"] == [sd["trash_id"]])
        # SD is the LAST RESORT, not refused (old series have nothing else): allowed by the profile minimum, never ahead of any HD release
        assert score == aq["sdScore"] >= profile["min_format_score"]
        assert aq["sdScore"] < min(aq["resolutionScores"].values())


def test_the_bootstrap_adopts_items_from_stock_profiles_into_the_configarr_profile() -> None:
    docs = render()
    cfg = json.loads(next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")["data"]["bootstrap.json"])
    for app in ("sonarr", "radarr"):
        assert cfg[app]["profile"]["name"] == values()["configarr"][app]["profile"]
        assert cfg[app]["profile"]["name"] not in cfg[app]["profile"]["adoptFrom"] and "Any" in cfg[app]["profile"]["adoptFrom"]


def test_configarr_reads_the_arr_keys_from_the_secret_and_runs_hardened() -> None:
    _, job = configarr()
    spec = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    (container,) = spec["containers"]
    env = {e["name"]: e for e in container["env"]}
    for app in ("SONARR", "RADARR"):
        ref = env[f"{app}_API_KEY"]["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"]) == ("arr-api-keys", f"{app}_API_KEY")
    assert env["TELEMETRY_ENABLED"]["value"] == "false"
    assert container["securityContext"]["readOnlyRootFilesystem"] is True and spec["securityContext"]["runAsNonRoot"] is True
    assert not any(v.get("persistentVolumeClaim") for v in spec["volumes"]), "Configarr never needs the media volume"


def test_bootstrap_takes_the_owners_accounts_from_an_optional_secret() -> None:
    job = next(d for d in render() if d["kind"] == "CronJob" and d["metadata"]["name"] == "arr-bootstrap")
    env = {e["name"]: e for e in job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]}
    for name in ("P2PBG_USERNAME", "P2PBG_PASSWORD", "OPENSUBTITLES_USERNAME", "OPENSUBTITLES_PASSWORD"):
        ref = env[name]["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"], ref["optional"]) == ("media-credentials", name, True), f"{name}: the stack must also run without the secret"
    assert env["BAZARR_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "arr-api-keys"
    ref = env["ALABALA_API_KEY"]["valueFrom"]["secretKeyRef"]
    assert (ref["name"], ref["key"], ref["optional"]) == ("alabala-key", "ALABALA_API_KEY", True)
    ref = env["IPTV_TOKEN"]["valueFrom"]["secretKeyRef"]
    assert (ref["name"], ref["key"], ref["optional"]) == ("iptv-token", "IPTV_TOKEN", True)


def test_jellyfin_live_tv_uses_the_in_cluster_gateway_only() -> None:
    docs = render()
    cfg = json.loads(next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")["data"]["bootstrap.json"])
    live = cfg["jellyfin"]["liveTv"]
    assert live["tuner"]["url"] == "http://bulsatcom.bulsatcom.svc.cluster.local:8080/playlist.m3u"
    assert live["guide"]["url"] == "http://bulsatcom.bulsatcom.svc.cluster.local:8080/epg.xml"
    assert "token" not in json.dumps(live).lower(), "the access token comes from the sealed secret, never from values"
    spec = deployments(docs)["jellyfin"]["spec"]["template"]["spec"]
    assert not spec.get("hostAliases"), "streams and logos follow the Service name; nothing is pinned to the public host any more"


# --- Jellyfin (player, NVENC) and Seerr (requests) ------------------------------------------------------------------------------


def media_mount(name: str) -> dict[str, Any]:
    spec = deployments(render())[name]["spec"]["template"]["spec"]
    (mount,) = [m for m in spec["containers"][0]["volumeMounts"] if m["name"] == "data"]
    return mount


def test_jellyfin_only_reads_the_library_and_keeps_transcodes_off_the_media_volume() -> None:
    spec = deployments(render())["jellyfin"]["spec"]["template"]["spec"]
    assert media_mount("jellyfin")["readOnly"] is True, "the player never writes the library (subtitles come from Bazarr)"
    volumes = {v["name"]: v for v in spec["volumes"]}
    assert volumes["transcodes"].get("emptyDir") and "persistentVolumeClaim" not in volumes["transcodes"]
    mounts = {m["name"]: m["mountPath"] for m in spec["containers"][0]["volumeMounts"]}
    assert mounts["transcodes"] == "/cache/transcodes" and mounts["config"] == "/config" and mounts["cache"] == "/cache"
    assert {v["persistentVolumeClaim"]["claimName"] for v in spec["volumes"] if "persistentVolumeClaim" in v} == {values()["media"]["claimName"], "jellyfin-config", "jellyfin-cache", "jellyfin-recordings"}


def test_jellyfin_gets_one_time_sliced_gpu_through_cdi() -> None:
    spec = deployments(render())["jellyfin"]["spec"]["template"]["spec"]
    # The GPU Operator's CDI + NRI toolkit injects the device; a runtimeClassName would need a runtime Talos 1.15 no longer has.
    assert "runtimeClassName" not in spec
    resources = spec["containers"][0]["resources"]
    assert resources["requests"]["nvidia.com/gpu"] == "1" and resources["limits"]["nvidia.com/gpu"] == "1"
    assert values()["bootstrap"]["jellyfin"]["encoding"]["HardwareAccelerationType"] == "nvenc"


def test_the_gateway_and_the_lan_address_reach_jellyfin_and_seerr_only_through_the_cilium_entities() -> None:
    docs = render()
    cilium = {d["metadata"]["name"]: d for d in docs if d["kind"] == "CiliumNetworkPolicy"}
    for name, policy in {"jellyfin-lan": "jellyfin", "seerr-gateway": "seerr"}.items():
        (rule,) = cilium[name]["spec"]["ingress"]
        assert "ingress" in rule["fromEntities"], f"{policy}: without it the Gateway cannot reach the pod under default-deny"
        assert "cluster" not in rule["fromEntities"], f"{policy}: no other pod may enter through this rule"
        assert [p["port"] for p in rule["toPorts"][0]["ports"]] == [str(values()[policy]["port"])]
    # Seerr is reachable only from the Gateway: no LAN address, no 'world'
    assert "world" not in cilium["seerr-gateway"]["spec"]["ingress"][0]["fromEntities"]


def test_jellyfin_lan_address_is_inside_the_lb_pool_and_unique() -> None:
    root = CHART.parents[3]
    ip = values()["jellyfin"]["lan"]["loadBalancerIP"]
    pool = yaml.safe_load((root / "k8s/infra/network/cilium/manifests-config/lb-ippool.yaml").read_text())["spec"]["blocks"][0]
    last = lambda a: int(a.rsplit(".", 1)[1])  # noqa: E731
    assert ip.rsplit(".", 1)[0] == pool["start"].rsplit(".", 1)[0] and last(pool["start"]) <= last(ip) <= last(pool["stop"])
    used = [
        line.split(":", 1)[1].strip().strip('"') for path in (root / "k8s").rglob("*.yaml") for line in path.read_text().splitlines() if "io.cilium/lb-ipam-ips:" in line
    ]
    assert ip not in used, f"{ip} is already a LoadBalancer address elsewhere"
    svc = next(d for d in render() if d["kind"] == "Service" and d["metadata"]["name"] == "jellyfin-lan")
    assert svc["metadata"]["annotations"]["io.cilium/lb-ipam-ips"] == ip and svc["spec"]["type"] == "LoadBalancer"
    assert not any(d["metadata"]["name"] == "jellyfin-lan" for d in render("jellyfin.lan.loadBalancerIP=") if d["kind"] == "Service"), "empty = no extra address"


def test_seerr_uses_the_arr_db_role_and_never_touches_the_media_volume() -> None:
    docs = render()
    dep = deployments(docs)["seerr"]["spec"]["template"]
    assert dep["metadata"]["labels"][values()["db"]["clientLabel"]] == "true", "without it the arr-db NetworkPolicy drops the connection"
    env = {e["name"]: e for e in dep["spec"]["containers"][0]["env"]}
    assert env["DB_TYPE"]["value"] == "postgres" and env["DB_HOST"]["value"] == f"{values()['db']['name']}-rw" and env["DB_NAME"]["value"] == "seerr"
    for key, secret_key in (("DB_USER", "username"), ("DB_PASS", "password")):
        ref = env[key]["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"]) == ("arr-db-seerr", secret_key)
    assert "seerr" not in {n.split("/")[1] for n, _, _ in media_pods(docs)}


def test_jellyfin_and_seerr_have_public_and_lan_routes_and_no_sso_proxy() -> None:
    root = CHART.parents[3]
    tools = yaml.safe_load((root / "access/access.yaml").read_text())["systems"]["tools"]
    registry = yaml.safe_load((root / "access/exposure.yaml").read_text())["entries"]
    for name, port in (("jellyfin", values()["jellyfin"]["port"]), ("seerr", values()["seerr"]["port"])):
        assert name not in tools, f"{name}: TV/phone apps cannot follow an SSO redirect; it keeps its own accounts"
        assert (registry[name]["service"], registry[name]["port"], registry[name]["scope"], registry[name]["lan"]) == (name, port, "both", f"{name}.lan")
        assert registry[name]["public"] == f"{name}.ogizhelev.com"
        route = yaml.safe_load((CHART / f"templates/httproute-{name}.yaml").read_text())
        assert route["spec"]["hostnames"] == [f"{name}.ogizhelev.com", f"{name}.lan"]


def test_bootstrap_hands_jellyfin_and_seerr_what_the_stack_decided() -> None:
    cm = next(d for d in render() if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")
    cfg = json.loads(cm["data"]["bootstrap.json"])
    assert cfg["seerr"]["radarr"]["profile"] == values()["configarr"]["radarr"]["profile"]
    assert cfg["seerr"]["sonarr"]["profile"] == values()["configarr"]["sonarr"]["profile"]
    assert {lib["path"] for lib in cfg["jellyfin"]["libraries"]} == {f"{values()['media']['mountPath']}/media/tv", f"{values()['media']['mountPath']}/media/movies"}
    job = next(d for d in render() if d["kind"] == "CronJob" and d["metadata"]["name"] == "arr-bootstrap")
    env = {e["name"]: e for e in job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]}
    for name in ("JELLYFIN_ADMIN_USERNAME", "JELLYFIN_ADMIN_PASSWORD"):
        ref = env[name]["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"], ref["optional"]) == ("jellyfin-admin", name, True)


def test_jellyfin_trusts_the_internal_ca_next_to_the_system_roots() -> None:
    """Channel logos come from the Gateway (internal CA); .NET must verify them, without losing the public roots (TMDB images)."""
    docs = render()
    ca = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "internal-ca")
    assert ca["data"]["internal-ca.crt"].strip() == (CHART.parents[3] / "ci/internal-ca.crt").read_text().strip(), "keep files/internal-ca.crt equal to ci/internal-ca.crt"
    spec = deployments(docs)["jellyfin"]["spec"]["template"]["spec"]
    env = {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}
    assert env["SSL_CERT_DIR"] == "/etc/ssl/certs:/internal-ca"
    (mount,) = [m for m in spec["containers"][0]["volumeMounts"] if m["name"] == "internal-ca"]
    assert mount["mountPath"] == "/internal-ca" and mount["readOnly"] is True


def test_sonarr_and_radarr_may_call_jellyfin_for_the_library_update_notification() -> None:
    docs = render()
    policy = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "jellyfin")
    allowed = {v for rule in policy["spec"]["ingress"] for peer in rule.get("from", []) for e in peer.get("podSelector", {}).get("matchExpressions", []) for v in e.get("values", [])}
    assert {"sonarr", "radarr"} <= allowed
    cfg = json.loads(next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")["data"]["bootstrap.json"])
    assert cfg["jellyfin"]["host"] == "jellyfin" and set(cfg["jellyfin"]["libraryUpdate"]) == {"sonarr", "radarr"}
    assert "onDownload" in cfg["jellyfin"]["libraryUpdate"]["sonarr"] and "onMovieDelete" in cfg["jellyfin"]["libraryUpdate"]["radarr"]


def test_jellyfin_records_onto_its_own_volume_never_the_media_volume() -> None:
    """The library volume stays whole, once, read-only for the player; recordings get a small volume of their own."""
    docs = render()
    spec = deployments(docs)["jellyfin"]["spec"]["template"]["spec"]
    mounts = {m["mountPath"]: m for m in spec["containers"][0]["volumeMounts"]}
    assert mounts["/data"]["readOnly"] is True and "subPath" not in mounts["/data"]
    assert mounts["/recordings"]["name"] == "recordings" and not mounts["/recordings"].get("readOnly")
    (volume,) = [v for v in spec["volumes"] if v["name"] == "recordings"]
    pvc = next(d for d in docs if d["kind"] == "PersistentVolumeClaim" and d["metadata"]["name"] == volume["persistentVolumeClaim"]["claimName"])
    assert pvc["metadata"]["name"] != values()["media"]["claimName"] and "Prune=false" in pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
    cfg = json.loads(next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")["data"]["bootstrap.json"])
    assert cfg["jellyfin"]["liveTv"]["recording"]["path"] == "/recordings", "Jellyfin must record where the writable volume is mounted"


def test_home_tile_pictures_ship_in_a_configmap_the_bootstrap_job_mounts() -> None:
    docs = render()
    tiles = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jellyfin-tiles")
    assert sorted(tiles["binaryData"]) == ["livetv.jpg", "movies.jpg", "recordings.jpg", "shows.jpg"]
    assert sum(len(v) for v in tiles["binaryData"].values()) < 900_000, "a ConfigMap is limited to 1 MiB"
    cfg = json.loads(next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")["data"]["bootstrap.json"])["jellyfin"]
    assert set(cfg["tiles"]) == {"Movies", "Shows", "Live TV", "Recordings"} and set(cfg["tiles"].values()) == set(tiles["binaryData"])
    job = next(d for d in docs if d["kind"] == "CronJob" and d["metadata"]["name"] == "arr-bootstrap")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert [m["mountPath"] for m in job["containers"][0]["volumeMounts"] if m["name"] == "tiles"] == [cfg["tilesDir"]]
    assert any(v["name"] == "tiles" and v["configMap"]["name"] == "jellyfin-tiles" for v in job["volumes"])
    for name in tiles["binaryData"]:
        assert (CHART / "files/tiles" / name).read_bytes()[:3] == b"\xff\xd8\xff", f"{name} must be a JPEG"


def test_jellyfin_theme_ships_in_a_configmap_the_bootstrap_job_mounts() -> None:
    docs = render()
    theme = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jellyfin-branding")
    assert theme["data"]["jellyfin.css"] == (CHART / "files/branding/jellyfin.css").read_text()
    assert "binaryData" in theme and (CHART / "files/branding/logo.png").read_bytes()[:4] == b"\x89PNG"
    assert theme["data"]["jellyfin.css"].count("__LOGO__") == 1, "the placeholder is replaced by the bootstrap job, once, in the variable"
    cfg = json.loads(next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")["data"]["bootstrap.json"])["jellyfin"]
    assert cfg["branding"] is True
    job = next(d for d in docs if d["kind"] == "CronJob" and d["metadata"]["name"] == "arr-bootstrap")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert [m["mountPath"] for m in job["containers"][0]["volumeMounts"] if m["name"] == "branding"] == [cfg["brandingDir"]]
    assert any(v["name"] == "branding" and v["configMap"]["name"] == "jellyfin-branding" for v in job["volumes"])
    assert sum(len(str(v)) for v in (*theme["data"].values(), *theme["binaryData"].values())) < 262_144, "must fit the last-applied annotation without SSA"


def test_jellyfin_serves_a_copy_of_its_web_client_with_our_icons() -> None:
    docs = render()
    icons = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jellyfin-favicon")
    assert sorted(icons["binaryData"]) == ["favicon.ico", "touchicon114.png", "touchicon144.png", "touchicon180.png", "touchicon512.png", "touchicon72.png"]
    assert (CHART / "files/favicon/favicon.ico").read_bytes()[:4] == b"\x00\x00\x01\x00", "favicon.ico must be an ICO"
    pod = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "jellyfin")["spec"]["template"]["spec"]
    (init,) = pod["initContainers"]
    main = pod["containers"][0]
    assert init["image"] == main["image"], "the copy must come from the very image that serves it"
    assert {"name": "JELLYFIN_WEB_DIR", "value": "/web"} in main["env"]
    assert init["securityContext"]["readOnlyRootFilesystem"] and all(m["name"] in {"web", "favicon"} for m in init["volumeMounts"])
    assert next(m for m in main["volumeMounts"] if m["name"] == "web")["readOnly"] is True
    assert any(v["name"] == "favicon" and v["configMap"]["name"] == "jellyfin-favicon" for v in pod["volumes"])
    assert "exit 1" in init["command"][2], "an icon that is not found (client layout changed) must fail the pod, not keep the stock icon silently"


def test_live_tv_default_screen_reaches_the_browser_through_a_script_injected_into_the_web_client() -> None:
    docs = render()
    icons = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jellyfin-favicon")
    script = icons["data"]["livetv-channels.js"]
    assert script == (CHART / "files/favicon/livetv-channels.js").read_text()
    assert 'getDisplayPreferences("usersettings"' in script and '"landing-"' in script and "localStorage" in script, "mirrors the server-side landing-* preference into the browser"
    assert 'getItem(key) === null' in script, "a screen the user picked (a present key) is never overwritten"
    pod = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "jellyfin")["spec"]["template"]["spec"]
    (init,) = pod["initContainers"]
    command = init["command"][2]
    assert "cp /icons/livetv-channels.js /web/livetv-channels.js" in command and '<head><script src="livetv-channels.js"></script>' in command
    assert "no <head>" in command, "a changed index.html must fail the pod loudly, not silently drop the script"


def p2pbg_definition() -> dict[str, Any]:
    return yaml.safe_load((CHART / "files/prowlarr/p2pbg-homelab.yml").read_text())


def test_prowlarr_gets_our_p2pbg_definition_as_a_custom_definition_and_the_bootstrap_uses_it() -> None:
    docs = render()
    definition = p2pbg_definition()
    assert definition["id"] == "p2pbg-homelab" and definition["id"] != "p2pbg", "own id: the stock definition is refreshed by Prowlarr"
    cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "prowlarr-definitions")
    assert yaml.safe_load(cm["data"]["p2pbg-homelab.yml"]) == definition
    prowlarr = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "prowlarr")["spec"]["template"]
    mounts = {m["name"]: m for m in prowlarr["spec"]["containers"][0]["volumeMounts"]}
    assert mounts["custom-definitions"]["mountPath"] == "/config/Definitions/Custom" and mounts["custom-definitions"]["readOnly"] is True
    assert any(v["name"] == "custom-definitions" and v["configMap"]["name"] == "prowlarr-definitions" for v in prowlarr["spec"]["volumes"])
    assert "checksum/definitions" in prowlarr["metadata"]["annotations"], "a changed definition must roll Prowlarr (it reads them at start)"
    for app in ("sonarr", "radarr"):
        dep = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == app)["spec"]["template"]
        assert all(m["name"] != "custom-definitions" for m in dep["spec"]["containers"][0]["volumeMounts"])
    cfg = json.loads(next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap")["data"]["bootstrap.json"])["prowlarr"]
    indexers = {i["definition"]: i for i in cfg["indexers"]}
    assert "p2pbg-homelab" in indexers and "p2pbg" not in indexers
    assert indexers["p2pbg-homelab"]["priority"] < min(i.get("priority", 25) for n, i in indexers.items() if n != "p2pbg-homelab")
    assert cfg["disable"][0] == "p2pbg"  # the dead-end indexers follow


def test_the_p2pbg_definition_titles_results_so_sonarr_can_parse_them_and_never_nests_if() -> None:
    fields = p2pbg_definition()["search"]["fields"]
    for name, field in fields.items():
        text = str(field.get("text", ""))
        assert text.count("{{ if") <= 1 and text.count("{{ end }}") <= 1, f"{name}: Prowlarr's template engine cannot nest {{{{ if }}}}"
    assert "Bulgarian" in fields["title"]["text"] and "bg_audio" in fields["title"]["text"]
    assert "torrent-flag-bg-audio" in fields["bg_audio"]["selector"]
    assert fields["dn"]["selector"].startswith('a[href^="magnet:')
    assert p2pbg_definition()["search"]["keywordsfilters"], "the tracker searches title text: 'Show S01E02' finds nothing, season/episode must be dropped"


def test_the_tiles_configmap_is_applied_server_side_because_its_pictures_exceed_the_last_applied_annotation_limit() -> None:
    tiles = next(d for d in render() if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jellyfin-tiles")
    assert "ServerSideApply=true" in tiles["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
    assert sum(len(v) for v in tiles["binaryData"].values()) > 262_144, "if the pictures ever shrink below the limit this guard can go"


def test_the_bulsatcom_gateway_is_in_cluster_only_and_threadfin_is_disabled() -> None:
    root = CHART.parents[3]
    values = yaml.safe_load((root / "k8s/apps/media/bulsatcom/values.yaml").read_text())
    assert values["config"]["publicBaseUrl"] == "", "links must follow the Service name that was called"
    assert not (root / "k8s/apps/media/bulsatcom/manifests/httproute.yaml").exists()
    exposure = yaml.safe_load((root / "access/exposure.yaml").read_text())["entries"]
    assert "bulsatcom" not in exposure and "threadfin" not in exposure
    threadfin = root / "k8s/apps/media/threadfin"
    assert not (threadfin / "application.yaml").exists() and (threadfin / "application.yaml.disabled").exists(), "disabled = kept in Git, not picked up by the root app"


def test_the_bulgarian_trackers_zamunda_and_alabala_are_indexers_alabala_with_its_api_key() -> None:
    indexers = {i["definition"]: i for i in values()["bootstrap"]["indexers"]}
    assert "credentials" not in indexers["zamundalife"] and indexers["zamundalife"]["flaresolverr"] is False  # public, no Cloudflare in front
    assert indexers["alabala-api"]["credentials"] == {"apikey": "ALABALA_API_KEY"}  # the schema field of the definition is `apikey`
    assert indexers["p2pbg-homelab"]["priority"] <= indexers["zamundalife"]["priority"] < 25  # Bulgarian trackers before the public English ones


def test_bazarr_uses_the_arr_db_role_not_sqlite() -> None:
    dep = deployments(render())["bazarr"]["spec"]["template"]
    assert dep["metadata"]["labels"][values()["db"]["clientLabel"]] == "true", "without it the arr-db NetworkPolicy drops the connection"
    env = {e["name"]: e for e in dep["spec"]["containers"][0]["env"]}
    assert env["POSTGRES_ENABLED"]["value"] == "true" and env["POSTGRES_HOST"]["value"] == f"{values()['db']['name']}-rw"
    assert env["POSTGRES_DATABASE"]["value"] == "bazarr" == next(iter(values()["db"]["roles"]["bazarr"]))
    for key, secret_key in (("POSTGRES_USERNAME", "username"), ("POSTGRES_PASSWORD", "password")):
        ref = env[key]["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"]) == ("arr-db-bazarr", secret_key)


def test_home_assistant_may_call_seerr_from_its_own_namespace() -> None:
    docs = render()
    policy = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "seerr")
    rule = next(r for r in policy["spec"]["ingress"] if r["from"][0].get("namespaceSelector"))
    (peer,) = rule["from"]
    assert peer["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "haos"} and peer["podSelector"]["matchLabels"] == {"app": "home-assistant"}
    assert rule["ports"] == [{"port": values()["seerr"]["port"], "protocol": "TCP"}]
    assert len(policy["spec"]["ingress"]) == 2, "the namespace-local rule (arr-bootstrap) stays"


def test_every_image_pin_of_the_stack_is_tracked_by_renovate() -> None:
    """Each `tag: "...@sha256:..."` in the values file has the `# renovate: depName=...` comment of format F1 right above it (a pin without
    it is never bumped), and the depName is the repository next to it."""
    lines = (CHART / "values.yaml").read_text().splitlines()
    pins = [i for i, line in enumerate(lines) if re.match(r'\s+tag:\s+"[^"@]+@sha256:[a-f0-9]{64}"', line)]
    assert len(pins) >= 12, "the stack has at least 12 image pins"
    for i in pins:
        comment = lines[i - 1].strip()
        repo = lines[i - 2].split("repository:")[1].strip()
        assert comment == f"# renovate: depName={repo}", f"values.yaml:{i + 1}: {repo} has no renovate comment"
    assert not [line for line in lines if re.match(r"\s+image:\s+\S+@sha256:", line)], "an inline image string cannot be tracked: split it into repository/tag"


def test_renovate_cannot_propose_the_junk_qbittorrent_tag_or_a_postgres_major() -> None:
    config = (CHART.parents[3] / ".github/renovate.json5").read_text()
    assert '"ghcr.io/linuxserver/qbittorrent"' in config and 'allowedVersions: "<10.0.0"' in config  # PR #275: 5.3.1 -> 20.04.1
    assert re.search(r'matchPackageNames: \["ghcr.io/cloudnative-pg/postgresql"\],\s+matchUpdateTypes: \["major"\],\s+enabled: false', config)


# --- Prometheus -------------------------------------------------------------------------------------------------------------------------


def monitors(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [d for d in docs if d["kind"] in {"ServiceMonitor", "PodMonitor"}]


def test_every_exporter_is_scraped_and_prometheus_alone_may_reach_its_port() -> None:
    v = values()
    docs = render()
    exportarr = {*v["arr"], "bazarr"}
    sidecars = {n: [c for c in d["spec"]["template"]["spec"]["containers"] if c["name"] == "exporter"] for n, d in deployments(docs).items() if n in exportarr}
    assert all(len(found) == 1 for found in sidecars.values()) and set(sidecars) == exportarr  # Sonarr, Radarr, Prowlarr, Bazarr: one exportarr each
    expected = {name: v["metrics"]["exportarr"]["port"] for name in exportarr} | {"qbittorrent-exporter": v["metrics"]["qbittorrent"]["port"], "jellyfin": v["jellyfin"]["port"]}
    by_policy = {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"].startswith("prometheus-")}
    assert {n.removeprefix("prometheus-") for n in by_policy} == set(expected), "one NetworkPolicy per scrape target"
    for app, port in expected.items():
        spec = by_policy[f"prometheus-{app}"]["spec"]
        assert spec["podSelector"]["matchLabels"] == {"app": app} and spec["policyTypes"] == ["Ingress"]
        (rule,) = spec["ingress"]
        (source,) = rule["from"]
        assert source["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": v["metrics"]["namespace"]}, app
        assert source["podSelector"]["matchLabels"] == {"app.kubernetes.io/name": "prometheus"}, f"{app}: any pod of the monitoring namespace would get in"
        assert rule["ports"] == [{"port": port, "protocol": "TCP"}], app
    scraped = set()
    for monitor in monitors(docs):
        if monitor["kind"] == "ServiceMonitor":
            scraped |= set(monitor["spec"]["selector"]["matchExpressions"][0]["values"])
        else:
            scraped.add(monitor["spec"]["selector"]["matchLabels"]["app"])
    assert scraped == set(expected), "an exporter nobody scrapes (or a scrape target without a NetworkPolicy)"


def test_the_exportarr_sidecars_use_the_sealed_keys_over_localhost_and_stay_hardened() -> None:
    v = values()
    for name, dep in deployments(render()).items():
        if name not in {*v["arr"], "bazarr"}:
            continue
        (exporter,) = [c for c in dep["spec"]["template"]["spec"]["containers"] if c["name"] == "exporter"]
        env = {e["name"]: e for e in exporter["env"]}
        port = (v["arr"].get(name) or v[name])["port"]
        assert env["URL"]["value"] == f"http://127.0.0.1:{port}", name  # the app's own API, never through the network
        assert "value" not in env["APIKEY"] and env["APIKEY"]["valueFrom"]["secretKeyRef"]["name"] == "arr-api-keys", f"{name}: the key comes from the sealed secret"
        assert exporter["args"] == [name] and exporter["image"].startswith(v["metrics"]["exportarr"]["image"]["repository"])
        assert exporter["ports"] == [{"name": "metrics", "containerPort": v["metrics"]["exportarr"]["port"]}]
        services = [d for d in render() if d["kind"] == "Service" and d["metadata"]["name"] == name]
        assert {p["name"] for p in services[0]["spec"]["ports"]} == {"http", "metrics"}, name


def test_the_qbittorrent_exporter_is_its_own_pod_that_uses_the_password_less_pod_network() -> None:
    v = values()
    docs = render()
    dep = deployments(docs)["qbittorrent-exporter"]
    spec = dep["spec"]["template"]["spec"]
    (container,) = spec["containers"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env == {"QBITTORRENT_HOST": "qbittorrent", "QBITTORRENT_PORT": str(v["qbittorrent"]["port"]), "EXPORTER_PORT": str(v["metrics"]["qbittorrent"]["port"])}, "no credentials: the whitelist is the gate"
    assert "qbittorrent-exporter" in v["qbittorrent"]["allowFrom"], "the pod network whitelist only helps when the NetworkPolicy lets the exporter in"
    assert all("persistentVolumeClaim" not in vol for vol in spec.get("volumes", []))  # no volume of its own besides scratch space
    # the qBittorrent pod itself is untouched (no sidecar: its egress is locked to the internet)
    qb = deployments(docs)["qbittorrent"]["spec"]["template"]["spec"]
    assert [c["name"] for c in qb["containers"]] == ["qbittorrent"]


def test_jellyfin_publishes_metrics_and_arr_bootstrap_switches_them_on() -> None:
    assert values()["bootstrap"]["jellyfin"]["server"]["EnableMetrics"] is True
    (monitor,) = [m for m in monitors(render()) if m["kind"] == "PodMonitor"]
    assert monitor["spec"]["selector"]["matchLabels"] == {"app": "jellyfin"}, "a PodMonitor: both Jellyfin Services select the pod and would scrape it twice"
    (endpoint,) = monitor["spec"]["podMetricsEndpoints"]
    assert (endpoint["port"], endpoint["path"]) == ("http", "/metrics")


def test_media_alerts_cover_the_exporters_and_the_dashboard_ships_next_to_the_other_dashboards() -> None:
    rules = [r for d in render() if d["kind"] == "PrometheusRule" for g in d["spec"]["groups"] for r in g["rules"]]
    names = [r["alert"] for r in rules]
    assert len(names) == len(set(names))
    assert {"MediaMetricsTargetDown", "ArrHealthError", "BazarrHealthIssue", "QBittorrentApiUnreachable"} <= set(names)
    target_down = next(r for r in rules if r["alert"] == "MediaMetricsTargetDown")
    assert f'{values()["db"]["name"]}-' in target_down["expr"], "the database pods have their own CloudNativePG alerts"
    dashboard = yaml.safe_load((CHART.parents[2] / "infra/monitoring/monitoring-config/manifests/media-stack-dashboard.configmap.yaml").read_text())
    assert dashboard["metadata"]["labels"] == {"grafana_dashboard": "1"} and dashboard["metadata"]["namespace"] == "monitoring"
    model = json.loads(dashboard["data"]["media-stack.json"])
    assert model["uid"] == "media-stack" and len(model["panels"]) > 10
    assert all(p["datasource"]["uid"] == "prometheus" for p in model["panels"]), "the provisioned Prometheus datasource has uid `prometheus`"
    assert len({p["id"] for p in model["panels"]}) == len(model["panels"])


def test_open_indexers_are_unique_need_no_account_and_foreign_ones_rank_behind_the_english_ones() -> None:
    """The ~70 account-free definitions (docs/torrents.md lists the rest): one entry each; a tracker with credentials names its secret keys."""
    entries = values()["bootstrap"]["indexers"]
    names = [e["definition"] for e in entries]
    assert len(names) == len(set(names)) and len(names) > 60
    for entry in entries:
        if "credentials" in entry:
            assert all(re.fullmatch(r"[A-Z0-9_]+", var) for var in entry["credentials"].values()), entry
    open_entries = [e for e in entries if "credentials" not in e]
    through_flaresolverr = {e["definition"] for e in open_entries if e.get("flaresolverr")}
    assert {"tokyotosho", "torrentdownload", "uindex", "xxxclub"} <= through_flaresolverr and "eztv" not in through_flaresolverr and "1337x" not in through_flaresolverr and len(through_flaresolverr) == 14, "the Cloudflare-challenged sites only: FlareSolverr is one Chrome, not a default"
    foreign = [e for e in open_entries if e.get("priority") == 40]
    assert {"rutor", "torrent9", "mikan", "torrentsome"} <= {e["definition"] for e in foreign}, "non-English trackers sit behind the English and Bulgarian ones (priority is compared before seeders)"
    assert {e["definition"]: e["priority"] for e in open_entries if e.get("priority", 25) < 25} == {"zamundalife": 15}, "only the Bulgarian tracker is ahead of the default 25"
    assert 1 <= values()["bootstrap"]["newIndexersPerRun"] <= 25, "the Job has a deadline of 600 s and every new indexer costs seconds"
    (cfg,) = [d for d in render() if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "arr-bootstrap"]
    assert json.loads(cfg["data"]["bootstrap.json"])["prowlarr"]["newIndexersPerRun"] == values()["bootstrap"]["newIndexersPerRun"]


def test_flaresolverr_runs_two_pods_that_replace_each_other_one_at_a_time() -> None:
    """One pod solves 4 challenges at once (waitress, hard-coded): the 16+ Cloudflare indexers need a pool, and an update must not stop it."""
    fs = values()["flaresolverr"]
    assert fs["replicas"] >= 2
    assert fs["resources"]["limits"]["memory"] == "2Gi" and fs["resources"]["requests"]["memory"] == "768Mi", "4 Chromium instances at ~0.5 GiB each"
    (deployment,) = [d for d in render() if d["kind"] == "Deployment" and d["metadata"]["name"] == "flaresolverr"]
    assert deployment["spec"]["replicas"] == fs["replicas"]
    assert deployment["spec"]["strategy"] == {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 1, "maxSurge": 0}}


def test_cleanuparr_uses_the_arr_db_role_and_never_touches_the_media_volume() -> None:
    docs = render()
    dep = deployments(docs)["cleanuparr"]["spec"]["template"]
    assert dep["metadata"]["labels"][values()["db"]["clientLabel"]] == "true", "without it the arr-db NetworkPolicy drops the connection"
    env = {e["name"]: e for e in dep["spec"]["containers"][0]["env"]}
    assert env["DATABASE_PROVIDER"]["value"] == "postgres", "the default is SQLite on the config volume; the stack keeps its state in arr-db"
    assert env["POSTGRES_HOST"]["value"] == f"{values()['db']['name']}-rw" and env["POSTGRES_DB"]["value"] == "cleanuparr"
    for key, secret_key in (("POSTGRES_USER", "username"), ("POSTGRES_PASS", "password")):
        ref = env[key]["valueFrom"]["secretKeyRef"]
        assert (ref["name"], ref["key"]) == ("arr-db-cleanuparr", secret_key)
    assert values()["db"]["roles"]["cleanuparr"] == ["cleanuparr"]
    assert "cleanuparr" not in {n.split("/")[1] for n, _, _ in media_pods(docs)}


def test_cleanuparr_is_reached_by_the_bootstrap_and_the_sso_proxy_only_and_reaches_the_arrs_and_qbittorrent() -> None:
    v = values()
    assert v["cleanuparr"]["allowFrom"] == ["arr-bootstrap"]
    for app in ("sonarr", "radarr"):
        assert "cleanuparr" in v["arr"][app]["allowFrom"]
    assert "cleanuparr" in v["qbittorrent"]["allowFrom"]
    cfg = bootstrap_config()["cleanuparr"]
    assert cfg["url"] == f"http://cleanuparr:{v['cleanuparr']['port']}"
    assert cfg["trustedNetworks"] == [v["qbittorrent"]["podNetwork"]]  # the pod network needs no login; ingress is gated by the policy
    assert bootstrap_config()["prowlarr"]["minimumSeeders"] >= 2


def test_qbittorrent_slots_are_not_held_by_dead_or_slow_torrents() -> None:
    prefs = values()["bootstrap"]["qbittorrent"]["preferences"]
    assert prefs["dont_count_slow_torrents"] is True and prefs["max_active_downloads"] == 10


def test_maintainerr_keeps_sqlite_on_its_own_volume_because_it_cannot_use_postgres_and_never_touches_the_media_volume() -> None:
    docs = render()
    dep = deployments(docs)["maintainerr"]["spec"]["template"]
    assert values()["db"]["clientLabel"] not in dep["metadata"]["labels"], "no arr-db connection: Maintainerr has no Postgres support"
    assert "maintainerr" not in values()["db"]["roles"]
    spec = dep["spec"]
    assert {m["mountPath"] for m in spec["containers"][0]["volumeMounts"]} == {"/opt/data", "/tmp"}
    assert next(v for v in spec["volumes"] if v["name"] == "data")["persistentVolumeClaim"]["claimName"] == "maintainerr-config"
    assert "maintainerr" not in {n.split("/")[1] for n, _, _ in media_pods(docs)}, "it deletes through Radarr/Sonarr, not on the volume"
    assert {e["name"]: e["value"] for e in spec["containers"][0]["env"]}["TELEMETRY"] == "off"


def test_maintainerr_may_call_jellyfin_the_arrs_and_seerr_and_is_reached_through_the_sso_proxy_only() -> None:
    v = values()
    for app in (v["arr"]["sonarr"], v["arr"]["radarr"], v["jellyfin"], v["seerr"]):
        assert "maintainerr" in app["allowFrom"]
    assert v["maintainerr"]["allowFrom"] == ["arr-bootstrap"]
    policy = policies(render())["maintainerr"]["spec"]["ingress"]
    assert len(policy) == 2 and "namespaceSelector" in policy[0]["from"][0] and policy[1]["from"][0]["podSelector"]["matchExpressions"][0]["values"] == ["arr-bootstrap"]
    assert "maintainerr" in v["qbittorrent"]["allowFrom"], "it removes the torrent through qBittorrent's API (pod network, no password)"
    assert bootstrap_config()["maintainerr"]["downloadClient"]["url"] == f"http://qbittorrent:{v['qbittorrent']['port']}"


SONARR_X265, RADARR_X265 = "47435ece6b99a0b477caf360e79ba0bb", "dc98083864ea246d05a42df0d05f81cc"  # TRaSH trash_ids of "x265 (HD)"


def test_x265_hd_is_allowed_in_both_profiles_not_refused_at_minus_10000() -> None:
    """TRaSH refuses 720p/1080p HEVC; old series (Boston Legal, Elementary) are then left with no acceptable release at all."""
    config, _ = configarr()
    x265 = values()["configarr"]["x265"]
    assert x265["trashIds"] == {"sonarr": SONARR_X265, "radarr": RADARR_X265}
    for app, trash_id in (("sonarr", SONARR_X265), ("radarr", RADARR_X265)):
        (assigned,) = [c for c in config[app]["main"]["custom_formats"] if c["trash_ids"] == [trash_id]]
        (target,) = assigned["assign_scores_to"]
        assert target["name"] == values()["configarr"][app]["profile"]
        assert target["score"] == x265["score"] >= config[app]["main"]["quality_profiles"][0]["min_format_score"]


def test_the_size_floors_are_lowered_for_both_apps_and_only_for_qualities_in_the_profile() -> None:
    """TRaSH's minimum MB/min assume x264; an x265 re-encode is half the size and was refused as "smaller than minimum allowed"."""
    config, _ = configarr()
    trash_min = {  # TRaSH sonarr/radarr quality-size json, MB per minute
        "sonarr": {"HDTV-720p": 10, "WEBRip-720p": 10, "WEBDL-720p": 10, "Bluray-720p": 17.1, "HDTV-1080p": 15, "WEBRip-1080p": 15, "WEBDL-1080p": 15, "Bluray-1080p": 50.4},
        "radarr": {"HDTV-720p": 17.1, "WEBRip-720p": 12.5, "WEBDL-720p": 12.5, "Bluray-720p": 25.7, "HDTV-1080p": 33.8, "WEBRip-1080p": 12.5, "WEBDL-1080p": 12.5, "Bluray-1080p": 50.8},
    }
    for app, kind in (("sonarr", "series"), ("radarr", "movie")):
        qd = config[app]["main"]["quality_definition"]
        assert qd["type"] == kind
        allowed = set(config[app]["main"]["quality_profiles"][0]["qualities"][0]["qualities"])
        sizes = {q["quality"]: q["min"] for q in qd["qualities"]}
        assert set(sizes) == set(trash_min[app]) and set(sizes) <= allowed
        assert all(0 < sizes[q] <= trash_min[app][q] * 0.5 for q in sizes), "at least halved: an x265 re-encode is about half the size"
        assert all(set(q) == {"quality", "min"} for q in qd["qualities"]), "max/preferred stay TRaSH's"


def test_a_multi_season_torrent_labelled_like_one_season_is_blocked_in_sonarr_only() -> None:
    """Sonarr refuses titles it parses as several seasons, but "Boston Legal - S01 to 5 (Complete)" (126 GB) was the one release it accepted for S01."""
    config, _ = configarr()
    ms = values()["configarr"]["multiSeason"]
    (fmt,) = [d for d in config["customFormatDefinitions"] if d["trash_id"] == "homelab-multi-season-sonarr"]
    assert not [d for d in config["customFormatDefinitions"] if d["trash_id"] == "homelab-multi-season-radarr"]
    assert all(s["implementation"] == "ReleaseTitleSpecification" and not s["required"] for s in fmt["specifications"]), "ORed"
    (assigned,) = [c for c in config["sonarr"]["main"]["custom_formats"] if c["trash_ids"] == ["homelab-multi-season-sonarr"]]
    assert assigned["assign_scores_to"][0]["score"] == ms["blockScore"] < config["sonarr"]["main"]["quality_profiles"][0]["min_format_score"]
    matcher = [re.compile(x) for x in ms["regexes"]]
    blocked = lambda title: any(m.search(title) for m in matcher)  # noqa: E731
    for title in (
        "Boston Legal - S01 to 5 (Complete) - Mp4 x264 AC3 1080p",
        "Boston Legal S1-S5 BG Audio s1e1 Bulgarian",
        "Boston Legal S01 2 3 4 5 -threesixtyp",
        "Boston Legal - Seasons 1-5 COMPLETE - HD - DAVENET (s01, s02, s03)",
        "Elementary S01-4 S01-S04 1080p WEB-DL x264-MIXED",
        "Show Season 1 - Season 3 1080p",
        "Show.Complete.Series.1080p.WEB-DL",
    ):
        assert blocked(title), title
    for title in (
        "Boston.Legal.S02.1080p.WEBRip.x265-KONTRAST",
        "Boston Legal (2004) S02 S02 (1080p AMZN WEB-DL x265 HEVC 10bit AAC 5 1 Vyndros)",
        "Elementary.S03E03.HDTV.XviD-AFG",
        "Show.S01E01-E05.720p.WEB-DL",
        "Show.S01E01-S01E03.720p",
        "Show.S03.-.1080p.WEB-DL.DD5.1",
        "Show S01 COMPLETE German WS DVDRip XviD INSPiRED",
        "Show.S02.2160p.WEB-DL.DDP5.1.Atmos.H.265",
        "Show S04 720p x265-ZMNT",
    ):
        assert not blocked(title), title


def test_season_packs_job_is_wired_to_sonarr_only_and_starts_as_a_dry_run() -> None:
    docs = render()
    job = next(d for d in docs if d["kind"] == "CronJob" and d["metadata"]["name"] == "season-packs")
    spec = job["spec"]["jobTemplate"]["spec"]["template"]
    assert spec["metadata"]["labels"]["app"] == "season-packs" and "season-packs" in values()["arr"]["sonarr"]["allowFrom"]
    assert "season-packs" not in values()["arr"]["radarr"]["allowFrom"] and "season-packs" not in values()["arr"]["prowlarr"]["allowFrom"]
    cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "season-packs")
    cfg = json.loads(cm["data"]["season-packs.json"])
    assert cfg["dryRun"] is False and cfg["maxSeasonSearches"] >= 1, "switched on after the dry run picked the Bulgarian Boston Legal pack"
    assert cfg["multiSeasonScore"] == values()["configarr"]["multiSeason"]["blockScore"] and cfg["url"] == "http://sonarr:8989"
    assert "def run(" in cm["data"]["season_packs.py"]


def test_missing_search_job_reaches_both_arr_apis_and_runs_on_a_worker() -> None:
    docs = render()
    job = next(d for d in docs if d["kind"] == "CronJob" and d["metadata"]["name"] == "missing-search")
    assert job["spec"]["schedule"] == "0 * * * *", "hourly"
    spec = job["spec"]["jobTemplate"]["spec"]["template"]
    assert spec["metadata"]["labels"]["app"] == "missing-search"
    for app in ("sonarr", "radarr"):
        assert "missing-search" in values()["arr"][app]["allowFrom"], f"the NetworkPolicy of {app} must admit the job"
    assert "missing-search" not in values()["arr"]["prowlarr"]["allowFrom"]
    env = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in spec["spec"]["containers"][0]["env"] if "valueFrom" in e}
    assert env["SONARR_API_KEY"]["key"] == "SONARR_API_KEY" and env["RADARR_API_KEY"]["key"] == "RADARR_API_KEY"
    cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "missing-search")
    cfg = json.loads(cm["data"]["missing-search.json"])
    assert cfg["sonarrUrl"] == "http://sonarr:8989" and cfg["radarrUrl"] == "http://radarr:7878"
    assert cfg["dryRun"] is False and cfg["perRun"] >= 1 and cfg["minHoursBetween"] >= 1
    assert "def run(" in cm["data"]["missing_search.py"]


def test_dead_or_cloudflare_blocked_indexers_are_handled() -> None:
    v = values()["bootstrap"]
    by_name = {i["definition"]: i for i in v["indexers"]}
    assert "eztv" not in by_name and "eztv" in v["removeIndexers"], "Prowlarr no longer ships the definition: it cannot be saved, so it is deleted and never re-created"
    assert by_name["tokyotosho"]["flaresolverr"] and by_name["torrentdownload"]["flaresolverr"], "both answer with a Cloudflare challenge"
