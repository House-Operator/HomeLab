"""scripts/media-secrets.py: random secrets sealed once, and the chart's references match what the script seals."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CHART = ROOT / "k8s/apps/media/media-stack"
_spec = importlib.util.spec_from_file_location("media_secrets", ROOT / "scripts/media-secrets.py")
assert _spec and _spec.loader
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class FakeSealer:
    """Records the plaintext Secret documents instead of sealing them (kubeseal needs the cluster)."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    def __call__(self, doc: dict[str, Any]) -> str:
        self.docs[doc["metadata"]["name"]] = doc
        return f"sealed:{doc['metadata']['name']}\n"


@pytest.fixture
def sealed(tmp_path: Path) -> tuple[dict[Path, str], FakeSealer]:
    sealer = FakeSealer()
    return script.build(seal=sealer, out_dir=tmp_path), sealer


def test_seals_one_api_key_secret_and_one_secret_per_database_role(sealed: tuple[dict[Path, str], FakeSealer]) -> None:
    out, sealer = sealed
    assert sorted(p.name for p in out) == sorted(
        ["arr-api-keys.sealedsecret.yaml", *(f"arr-db-{r}.sealedsecret.yaml" for r in script.DB_ROLES)]
    )
    assert set(sealer.docs["arr-api-keys"]["stringData"]) == set(script.API_KEY_NAMES)


def test_api_keys_are_32_hex_and_distinct(sealed: tuple[dict[Path, str], FakeSealer]) -> None:
    keys = sealed[1].docs["arr-api-keys"]["stringData"]
    assert all(re.fullmatch(r"[0-9a-f]{32}", value) for value in keys.values())
    assert len(set(keys.values())) == len(keys)


def test_database_secrets_are_basic_auth_with_the_role_name_and_a_strong_password(sealed: tuple[dict[Path, str], FakeSealer]) -> None:
    for role in script.DB_ROLES:
        doc = sealed[1].docs[f"arr-db-{role}"]
        assert doc["type"] == "kubernetes.io/basic-auth"
        assert doc["stringData"]["username"] == role
        assert len(doc["stringData"]["password"]) >= 40
        assert doc["metadata"]["labels"] == {"cnpg.io/reload": "true"}  # CNPG reloads the role when it changes


def test_two_runs_never_produce_the_same_secrets() -> None:
    first, second = FakeSealer(), FakeSealer()
    script.build(seal=first)
    script.build(seal=second)
    assert first.docs["arr-api-keys"]["stringData"] != second.docs["arr-api-keys"]["stringData"]


def test_missing_seals_only_the_files_that_do_not_exist_yet_and_never_touches_existing_secrets(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(script, "UNIT", tmp_path)
    monkeypatch.setattr(script, "API_KEYS_OUT", tmp_path / "arr-api-keys.sealedsecret.yaml")
    for path in (script.API_KEYS_OUT, *(script.db_out(r) for r in script.DB_ROLES if r != "cleanuparr")):
        path.write_text("existing")
    sealer = FakeSealer()
    out = script.build(seal=sealer, missing=True)
    assert list(out) == [script.db_out("cleanuparr")]  # the one new role; the API keys and the other passwords stay as they are
    assert list(sealer.docs) == ["arr-db-cleanuparr"]
    assert set(script.build(seal=FakeSealer())) >= {script.API_KEYS_OUT, *(script.db_out(r) for r in script.DB_ROLES)}  # default: everything


def test_committed_sealed_files_exist_for_every_secret_and_are_bound_to_name_and_namespace() -> None:
    for role in script.DB_ROLES:
        doc = yaml.safe_load(script.db_out(role).read_text())
        assert (doc["kind"], doc["metadata"]["name"], doc["metadata"]["namespace"]) == ("SealedSecret", f"arr-db-{role}", "media-stack")
        assert set(doc["spec"]["encryptedData"]) == {"username", "password"}
        assert doc["spec"]["template"]["type"] == "kubernetes.io/basic-auth"
    keys = yaml.safe_load(script.API_KEYS_OUT.read_text())
    assert set(keys["spec"]["encryptedData"]) == set(script.API_KEY_NAMES)


def test_no_plaintext_secret_is_committed() -> None:
    for path in [script.API_KEYS_OUT, *(script.db_out(r) for r in script.DB_ROLES)]:
        assert "stringData" not in path.read_text()


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_chart_roles_and_secrets_agree_with_the_script() -> None:
    rendered = subprocess.run(
        ["helm", "template", "media-stack", str(CHART), "-n", "media-stack"], check=True, capture_output=True, text=True
    ).stdout
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    (cluster,) = [d for d in docs if d["kind"] == "Cluster"]
    roles = {r["name"]: r["passwordSecret"]["name"] for r in cluster["spec"]["managed"]["roles"]}
    assert set(roles) == set(script.DB_ROLES)
    assert all(secret == f"arr-db-{role}" for role, secret in roles.items())
    # every database is owned by a managed role and retained on delete
    databases = [d for d in docs if d["kind"] == "Database"]
    assert {d["spec"]["owner"] for d in databases} == set(script.DB_ROLES)
    assert all(d["spec"]["databaseReclaimPolicy"] == "retain" for d in databases)
    assert {"sonarr-main", "sonarr-log", "radarr-main", "radarr-log", "prowlarr-main", "prowlarr-log", "seerr", "seerr-adi", "bazarr", "cleanuparr"} == {
        d["spec"]["name"] for d in databases
    }
    sealed_names = {d["metadata"]["name"] for d in docs if d["kind"] == "SealedSecret"}
    assert {f"arr-db-{r}" for r in script.DB_ROLES} | {"arr-api-keys"} <= sealed_names


# --- scripts/media-credentials.py: the owner's own accounts (p2pbg, OpenSubtitles) sealed into one optional Secret -------

_cred_spec = importlib.util.spec_from_file_location("media_credentials", ROOT / "scripts/media-credentials.py")
assert _cred_spec and _cred_spec.loader
credentials = importlib.util.module_from_spec(_cred_spec)
_cred_spec.loader.exec_module(credentials)


def test_credentials_seal_only_the_accounts_given(tmp_path: Path) -> None:
    sealer = FakeSealer()
    out = credentials.build({"p2pbg.com": ("alice", "s3cret"), "opensubtitles.com": ("", "")}, seal=sealer, out=tmp_path / "c.yaml")
    assert list(out) == [tmp_path / "c.yaml"]
    doc = sealer.docs["media-credentials"]
    assert doc["metadata"]["namespace"] == "media-stack"
    assert doc["stringData"] == {"P2PBG_USERNAME": "alice", "P2PBG_PASSWORD": "s3cret"}


def test_credentials_refuse_a_username_without_password_and_an_empty_run(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        credentials.build({"p2pbg.com": ("alice", "")}, seal=FakeSealer(), out=tmp_path / "c.yaml")
    with pytest.raises(SystemExit):
        credentials.build({}, seal=FakeSealer(), out=tmp_path / "c.yaml")


def test_credential_keys_match_what_the_chart_reads() -> None:
    """Every key the script can seal is one the chart references (bootstrap env) and vice versa - a typo would silently skip an indexer."""
    chart_text = (CHART / "templates/bootstrap.yaml").read_text() + (CHART / "values.yaml").read_text()
    for _, user_key, password_key in credentials.ACCOUNTS:
        assert user_key in chart_text and (password_key is None or password_key in chart_text)


def test_the_jellyfin_admin_has_its_own_secret_so_the_other_accounts_need_not_be_retyped(tmp_path: Path) -> None:
    sealer = FakeSealer()
    out = credentials.build({"Jellyfin admin": ("owner", "pw")}, secret="jellyfin-admin", seal=sealer)
    assert [p.name for p in out] == ["jellyfin-admin.sealedsecret.yaml"]
    assert sealer.docs["jellyfin-admin"]["stringData"] == {"JELLYFIN_ADMIN_USERNAME": "owner", "JELLYFIN_ADMIN_PASSWORD": "pw"}
    with pytest.raises(SystemExit):  # an account of another Secret is not accepted here
        credentials.build({"p2pbg.com": ("alice", "x")}, secret="jellyfin-admin", seal=FakeSealer())


def test_the_alabala_api_key_has_its_own_secret(tmp_path: Path) -> None:
    sealer = FakeSealer()
    out = credentials.build({"AlaBala API key": ("k3y", "")}, secret="alabala-key", seal=sealer)
    assert [p.name for p in out] == ["alabala-key.sealedsecret.yaml"]
    assert sealer.docs["alabala-key"]["stringData"] == {"ALABALA_API_KEY": "k3y"}


def test_databases_are_created_in_the_same_sync_wave_as_the_apps_that_need_them() -> None:
    """A later wave deadlocks Argo CD: wave 0 waits for the new app to be Healthy, which needs its database from wave 1."""
    rendered = subprocess.run(["helm", "template", "media-stack", str(CHART), "-n", "media-stack"], check=True, capture_output=True, text=True).stdout
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    waves = lambda d: int(d["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"))  # noqa: E731
    app_waves = {waves(d) for d in docs if d["kind"] == "Deployment"}
    for database in (d for d in docs if d["kind"] == "Database"):
        assert waves(database) <= min(app_waves), database["metadata"]["name"]
