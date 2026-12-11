"""Tests for hack/lint/access.py (GitHub team -> role generator)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "access.py"
_spec = importlib.util.spec_from_file_location("access_render", SCRIPT)
assert _spec and _spec.loader
access = importlib.util.module_from_spec(_spec)
sys.modules["access_render"] = access
_spec.loader.exec_module(access)


def data() -> dict:
    return {
        "org": "House-Operator",
        "teams": ["admins", "viewonly"],
        "systems": {
            "kubernetes": {"admins": "cluster-admin", "viewonly": "view"},
            "argocd": {"admins": "role:admin", "viewonly": "role:readonly"},
            "vault": {"admins": "admin", "viewonly": "viewonly"},
            "grafana": {"viewonly": "Viewer", "admins": "Admin"},
            "tools": {
                "code": {
                    "title": "code-server",
                    "host": "code.hass.lan",
                    "upstream": "http://home-assistant-code.haos.svc.cluster.local:8443",
                    "teams": ["admins"],
                },
                "mqtt": {
                    "title": "MQTT Explorer",
                    "host": "mqtt.hass.lan",
                    "upstream": "http://mqtt-explorer.haos.svc.cluster.local:4000",
                    "teams": ["admins", "viewonly"],
                },
            },
        },
    }


def test_repo_is_in_sync_with_access_yaml() -> None:
    """The committed generated blocks equal what access/access.yaml renders (CI --check)."""
    assert access.main(["--check"]) == 0


def test_real_source_is_valid() -> None:
    assert access.validate(access.load()) == []


def test_adding_a_team_is_one_edit_per_system() -> None:
    d = data()
    d["teams"].append("guests")
    d["systems"]["kubernetes"]["guests"] = "view"
    d["systems"]["grafana"]["guests"] = "Viewer"
    crb = list(yaml.safe_load_all(access.render_clusterrolebindings(d)))
    assert [c["metadata"]["name"] for c in crb] == [
        "github-admins",
        "github-viewonly",
        "github-guests",
    ]
    assert crb[2]["subjects"][0]["name"] == "House-Operator:guests"
    assert "House-Operator:guests" in access.grafana_lines(d)[0]
    # a team missing from a system gets no access there
    assert all("guests" not in line for line in access.argocd_lines(d))


def test_grafana_most_privileged_role_wins_regardless_of_order() -> None:
    (line,) = access.grafana_lines(data())
    assert line.index("'Admin'") < line.index("'Viewer'")
    assert line.endswith("|| ''\"")


def test_argocd_lines() -> None:
    assert access.argocd_lines(data()) == [
        "g, House-Operator:admins, role:admin",
        "g, House-Operator:viewonly, role:readonly",
    ]


def test_vault_lines_define_groups_and_aliases(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "viewonly.hcl").write_text('path "sys/health" {\n  capabilities = ["read"]\n}\n')
    monkeypatch.setattr(access, "VAULT_POLICY_DIR", tmp_path)
    text = "\n".join(access.vault_lines(data()))
    assert 'name="github-admins" type="external" policies="admin"' in text
    assert 'name="github-viewonly" type="external" policies="viewonly"' in text
    assert 'name="House-Operator:viewonly"' in text
    assert "vault policy write" in text
    assert text.count("identity/group-alias") == 2


def test_vault_policy_with_single_quote_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "viewonly.hcl").write_text("# it's not allowed\n")
    monkeypatch.setattr(access, "VAULT_POLICY_DIR", tmp_path)
    with pytest.raises(access.Problem):
        access.vault_lines(data())


def test_replace_block_keeps_surroundings_and_indent() -> None:
    text = "a:\n  b: 1\n    # BEGIN access (generated)\n    old\n    # END access (generated)\n  c: 2"
    out = access.replace_block(text, ["new1", "new2"], "x")
    assert out.split("\n")[0:2] == ["a:", "  b: 1"]
    assert "    new1\n    new2\n" in out
    assert "old" not in out
    assert out.endswith("  c: 2")
    # idempotent
    assert access.replace_block(out, ["new1", "new2"], "x") == out


@pytest.mark.parametrize("text", ["nothing", "# BEGIN access (generated)\n", "# END access (generated)\n# BEGIN access (generated)\n"])
def test_replace_block_needs_a_marker_pair(text: str) -> None:
    with pytest.raises(access.Problem):
        access.replace_block(text, [], "x")


def test_validate_reports_mistakes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(access, "VAULT_POLICY_DIR", tmp_path)
    d = data()
    d["systems"]["kubernetes"]["viewonly"] = "root-of-all-evil"
    d["systems"]["argocd"]["ghost"] = "role:admin"
    d["systems"]["grafana"]["viewonly"] = "God"
    d["teams"].append("Bad Slug")
    errors = "\n".join(access.validate(d))
    assert "root-of-all-evil" in errors
    assert "ghost" in errors
    assert "God" in errors
    assert "Bad Slug" in errors
    assert "viewonly.hcl" in errors  # vault policy file missing in the temp dir


def test_validate_requires_every_system() -> None:
    d = data()
    del d["systems"]["vault"]
    assert any("systems.vault" in e for e in access.validate(d))


def entries(rendered: str) -> list[dict]:
    """The blueprint entries of a generated ConfigMap (authentik tags like !Find / !KeyOf are kept as strings)."""

    class Loader(yaml.SafeLoader):
        pass

    def tagged(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> tuple[str, object]:
        if isinstance(node, yaml.SequenceNode):
            return suffix, loader.construct_sequence(node, deep=True)
        return suffix, loader.construct_scalar(node)  # type: ignore[arg-type]

    Loader.add_multi_constructor("!", tagged)
    config_map = yaml.safe_load(rendered)
    (blueprint,) = config_map["data"].values()
    return yaml.load(blueprint, Loader=Loader)["entries"]  # noqa: S506  (safe loader subclass)


def test_blueprint_access_binds_every_application_to_its_teams() -> None:
    d = data()
    bindings = [e for e in entries(access.blueprint_access(d)) if e["model"] == "authentik_policies.policybinding"]
    by_app: dict[str, list[str]] = {}
    for b in bindings:
        (_, (_, (_, slug))) = b["identifiers"]["target"]  # !Find [model, [slug, <slug>]]
        by_app.setdefault(slug, []).append(b["identifiers"]["group"][1])  # !KeyOf group-<team>
    # four OIDC systems + the two tools, each bound; mqtt additionally lets viewonly in
    assert {app: sorted(groups) for app, groups in by_app.items()} == {
        "kubernetes": ["group-admins", "group-viewonly"],
        "argocd": ["group-admins", "group-viewonly"],
        "vault": ["group-admins", "group-viewonly"],
        "grafana": ["group-admins", "group-viewonly"],
        "code": ["group-admins"],
        "mqtt": ["group-admins", "group-viewonly"],
    }
    groups = [e["identifiers"]["name"] for e in entries(access.blueprint_access(d)) if e["model"] == "authentik_core.group"]
    assert groups == ["House-Operator:admins", "House-Operator:viewonly"]


def test_blueprint_tools_creates_provider_application_and_outpost_binding() -> None:
    es = entries(access.blueprint_tools(data()))
    providers = [e for e in es if e["model"] == "authentik_providers_proxy.proxyprovider"]
    assert [p["attrs"]["external_host"] for p in providers] == ["https://code.hass.lan", "https://mqtt.hass.lan"]
    assert providers[0]["attrs"]["internal_host"].endswith(":8443")
    assert all(p["attrs"]["mode"] == "proxy" for p in providers)
    (outpost,) = [e for e in es if e["model"] == "authentik_outposts.outpost"]
    assert outpost["attrs"]["providers"] == [("KeyOf", "provider-code"), ("KeyOf", "provider-mqtt")]
    assert outpost["identifiers"] == {"managed": "goauthentik.io/outposts/embedded"}


def test_tools_route_serves_https_and_redirects_http() -> None:
    https, redirect = list(yaml.safe_load_all(access.tools_route(data())))
    assert https["spec"]["hostnames"] == ["code.hass.lan", "mqtt.hass.lan"]
    assert https["spec"]["parentRefs"][0]["sectionName"] == "lan-tls-hass-tools"
    assert redirect["spec"]["parentRefs"][0]["sectionName"] == "lan"
    assert redirect["spec"]["rules"][0]["filters"][0]["requestRedirect"]["scheme"] == "https"


def test_github_org_line_comes_from_the_org() -> None:
    assert access.github_org_lines(data()) == ['organization = "House-Operator"']


def test_vault_removes_groups_of_teams_that_left_access_yaml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "viewonly.hcl").write_text('path "sys/health" {\n  capabilities = ["read"]\n}\n')
    monkeypatch.setattr(access, "VAULT_POLICY_DIR", tmp_path)
    text = "\n".join(access.vault_lines(data()))
    assert 'KEEP=" github-admins github-viewonly "' in text
    assert "vault delete" in text and "identity/group/name/$NAME" in text


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.update(host="code.example.com"), "hass.lan"),
        (lambda t: t.update(host="a.b.hass.lan"), "hass.lan"),
        (lambda t: t.update(upstream="ftp://x"), "http(s)"),
        (lambda t: t.update(teams=[]), "non-empty"),
        (lambda t: t.update(teams=["nobody"]), "not listed under teams"),
        (lambda t: t.pop("title"), "title"),
    ],
)
def test_validate_rejects_bad_tools(change, message: str) -> None:  # noqa: ANN001
    d = data()
    change(d["systems"]["tools"]["code"])
    assert any(message in e for e in access.validate(d))


def test_validate_rejects_duplicate_tool_host_and_reserved_name() -> None:
    d = data()
    d["systems"]["tools"]["mqtt"]["host"] = "code.hass.lan"
    d["systems"]["tools"]["vault"] = dict(d["systems"]["tools"]["code"], host="vault.hass.lan")
    errors = "\n".join(access.validate(d))
    assert "duplicate host" in errors
    assert "not one of" in errors  # a tool may not shadow an OIDC system's application slug


def test_embedded_outpost_uses_the_public_host_for_browser_redirects() -> None:
    """The 2026.11 embedded outpost builds browser redirects from `authentik_host`; localhost would send users
    to http://localhost:9000/application/o/authorize/."""
    text = access.blueprint_tools(access.load())
    assert "authentik_host: https://auth.ogizhelev.com" in text
    assert "http://localhost" not in text
