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
            "hass-tools": ["admins"],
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


def test_oauth2_proxy_allowed_groups() -> None:
    d = data()
    assert access.oauth2_proxy_lines(d) == ["allowedGroups:", "  - House-Operator:admins"]
    d["systems"]["hass-tools"].append("viewonly")
    assert access.oauth2_proxy_lines(d)[-1] == "  - House-Operator:viewonly"


def test_validate_rejects_unknown_tool_team() -> None:
    d = data()
    d["systems"]["hass-tools"] = ["nobody"]
    assert any("hass-tools" in e for e in access.validate(d))
