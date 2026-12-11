"""The authentik blueprints (config as code, k8s/apps/auth/authentik) are valid before they reach a cluster.

A blueprint that fails is applied atomically => rolled back, and nobody notices until a login is missing. These tests
catch what can be caught offline: unknown models/attributes/enum values (against a vendored subset of authentik's own
`blueprints/schema.json`), dangling `!KeyOf`/dependency references, `!Env` variables nobody provides, and chart values
that mount a ConfigMap which does not exist.

Regenerate hack/lint/tests/authentik_blueprint_models.json on an authentik upgrade: for every model used in the
blueprints copy `definitions["model_<name>"]["properties"]` (names, plus `enum` where present) from
https://github.com/goauthentik/authentik/blob/<version>/blueprints/schema.json.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
UNIT = ROOT / "k8s/apps/auth/authentik"
MODELS = json.loads((Path(__file__).parent / "authentik_blueprint_models.json").read_text())["models"]
# Flows/keypairs/scope mappings that authentik itself ships (referenced with !Find, never created here).
BUILTIN_FLOWS = {"default-provider-authorization-implicit-consent", "default-provider-invalidation-flow"}
BUILTIN_MANAGED = {
    "goauthentik.io/providers/oauth2/scope-openid",
    "goauthentik.io/providers/oauth2/scope-email",
    "goauthentik.io/providers/oauth2/scope-profile",
    "goauthentik.io/providers/oauth2/scope-offline_access",
    "goauthentik.io/providers/proxy/scope-proxy",
}

_spec = importlib.util.spec_from_file_location("authentik_secrets", ROOT / "scripts/authentik-secrets.py")
assert _spec and _spec.loader
secrets_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(secrets_script)


class Tag:
    def __init__(self, name: str, value: object) -> None:
        self.name, self.value = name, value

    def __repr__(self) -> str:
        return f"!{self.name} {self.value!r}"


def _loader() -> type[yaml.SafeLoader]:
    class Loader(yaml.SafeLoader):
        pass

    def tagged(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Tag:
        if isinstance(node, yaml.SequenceNode):
            return Tag(suffix, loader.construct_sequence(node, deep=True))
        return Tag(suffix, loader.construct_scalar(node))  # type: ignore[arg-type]

    Loader.add_multi_constructor("!", tagged)
    return Loader


def blueprints() -> dict[str, tuple[str, dict]]:
    """{blueprint name: (ConfigMap name, parsed blueprint)} for every blueprint ConfigMap of the unit."""
    found: dict[str, tuple[str, dict]] = {}
    for path in sorted((UNIT / "manifests").glob("blueprint-*.configmap.yaml")):
        config_map = yaml.safe_load(path.read_text())
        for key, text in config_map["data"].items():
            assert key.endswith(".yaml"), f"{path.name}: authentik only discovers keys ending in .yaml"
            doc = yaml.load(text, Loader=_loader())  # noqa: S506  (SafeLoader subclass)
            name = doc["metadata"]["name"]
            assert name not in found, f"duplicate blueprint name {name}"
            found[name] = (config_map["metadata"]["name"], doc)
    return found


def walk(value: object):
    """Every Tag nested anywhere in a parsed blueprint."""
    if isinstance(value, Tag):
        yield value
        yield from walk(value.value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def test_there_are_five_blueprints() -> None:
    assert sorted(blueprints()) == [
        "HomeLab - Access",
        "HomeLab - Applications",
        "HomeLab - GitHub source",
        "HomeLab - Sign-in and passkeys",
        "HomeLab - Tools",
    ]


def test_every_entry_uses_known_models_attributes_and_enum_values() -> None:
    problems: list[str] = []
    for name, (_, doc) in blueprints().items():
        assert doc["version"] == 1
        for index, entry in enumerate(doc["entries"]):
            model = MODELS.get(entry["model"])
            where = f"{name} #{index} {entry['model']}"
            if model is None:
                problems.append(f"{where}: model not in authentik_blueprint_models.json (new model? regenerate it)")
                continue
            for section in ("attrs", "identifiers"):
                for attribute, value in (entry.get(section) or {}).items():
                    if attribute not in model:
                        problems.append(f"{where}: unknown {section} key '{attribute}'")
                    allowed = model.get(attribute, {}).get("enum")
                    if allowed and not isinstance(value, Tag) and value not in allowed:
                        problems.append(f"{where}: {attribute}={value!r} not in {allowed}")
    assert not problems, "\n".join(problems)


def test_references_resolve() -> None:
    all_blueprints = blueprints()
    problems: list[str] = []
    for name, (_, doc) in all_blueprints.items():
        seen: set[str] = set()
        for index, entry in enumerate(doc["entries"]):
            for tag in walk(entry):
                if tag.name == "KeyOf" and tag.value not in seen:
                    problems.append(f"{name} #{index}: !KeyOf {tag.value} is not defined EARLIER in the same blueprint")
                if tag.name == "Find" and tag.value[0] == "authentik_flows.flow":
                    slug = tag.value[1][1]
                    own = {
                        e["identifiers"]["slug"]
                        for _, d in all_blueprints.values()
                        for e in d["entries"]
                        if e["model"] == "authentik_flows.flow"
                    }
                    if slug not in own | BUILTIN_FLOWS:
                        problems.append(f"{name} #{index}: flow '{slug}' is neither built in nor defined here")
                if tag.name == "Find" and tag.value[1][0] == "managed" and tag.value[1][1] not in BUILTIN_MANAGED:
                    problems.append(f"{name} #{index}: unknown built-in object {tag.value[1][1]}")
            if entry["model"] == "authentik_blueprints.metaapplyblueprint":
                dependency = entry["attrs"]["identifiers"]["name"]
                if dependency not in all_blueprints:
                    problems.append(f"{name}: depends on unknown blueprint '{dependency}'")
            if "id" in entry:
                seen.add(entry["id"])
    assert not problems, "\n".join(problems)


def test_env_variables_are_provided_by_the_secrets_script() -> None:
    used = {
        tag.value if isinstance(tag.value, str) else tag.value[0]
        for _, doc in blueprints().values()
        for tag in walk(doc["entries"])
        if tag.name == "Env"
    }
    assert used, "the blueprints read no secrets at all?"
    assert used <= set(secrets_script.AUTHENTIK_KEYS), used - set(secrets_script.AUTHENTIK_KEYS)


def test_chart_mounts_exactly_the_blueprint_configmaps() -> None:
    values = yaml.safe_load((UNIT / "values.yaml").read_text())
    mounted = set(values["blueprints"]["configMaps"])
    existing = {cm for cm, _ in blueprints().values()}
    assert mounted == existing


def test_every_application_is_access_controlled() -> None:
    """An application without a policy binding is open to every signed-in user: all of them must be bound."""
    all_blueprints = blueprints()
    apps = {
        e["identifiers"]["slug"]
        for _, d in all_blueprints.values()
        for e in d["entries"]
        if e["model"] == "authentik_core.application"
    }
    bound = {
        e["identifiers"]["target"].value[1][1]
        for _, d in all_blueprints.values()
        for e in d["entries"]
        if e["model"] == "authentik_policies.policybinding" and isinstance(e["identifiers"].get("target"), Tag)
        and e["identifiers"]["target"].name == "Find"
    }
    assert apps == bound, f"unbound: {apps - bound}, binding without application: {bound - apps}"


def test_every_oidc_provider_allows_the_authorization_code_flow() -> None:
    """authentik 2026.11 defaults `grant_types` to EMPTY: without it every authorize request is refused
    (invalid_request) and the consumer only shows "login denied"."""
    providers = [
        e["attrs"]
        for _, d in blueprints().values()
        for e in d["entries"]
        if e["model"] == "authentik_providers_oauth2.oauth2provider"
    ]
    assert providers
    for attrs in providers:
        assert "authorization_code" in attrs.get("grant_types", []), attrs["client_id"]


def test_our_brand_is_the_default_so_the_homelab_sign_in_flow_is_used() -> None:
    """A brand only applies to hosts matching its domain or when it is the default; `authentik-default`
    matches no host, so without default=true authentik shows the stock login (no GitHub, no passkeys)."""
    brands = [
        e
        for _, d in blueprints().values()
        for e in d["entries"]
        if e["model"] == "authentik_brands.brand"
    ]
    assert len(brands) == 1
    assert brands[0]["attrs"]["default"] is True
    assert "flow_authentication" in brands[0]["attrs"]


def _hours(value: str) -> int:
    match = re.fullmatch(r"hours=(\d+)", str(value))
    assert match, value
    return int(match.group(1))


def test_session_and_token_lifetimes_are_short() -> None:
    """Group changes only apply at the next GitHub login, so every lifetime is capped: OIDC access tokens 1 h,
    refresh tokens / proxy sessions / authentik sessions 3 h."""
    seen = 0
    for _, d in blueprints().values():
        for e in d["entries"]:
            attrs = e.get("attrs", {})
            if e["model"] == "authentik_providers_oauth2.oauth2provider":
                assert _hours(attrs["access_token_validity"]) <= 1, attrs["client_id"]
                assert _hours(attrs["refresh_token_validity"]) <= 3, attrs["client_id"]
                seen += 1
            elif e["model"] == "authentik_providers_proxy.proxyprovider":
                assert _hours(attrs["access_token_validity"]) <= 3
                assert _hours(attrs["refresh_token_validity"]) <= 3
                seen += 1
            elif e["model"] == "authentik_stages_user_login.userloginstage":
                assert _hours(attrs["session_duration"]) <= 3
                seen += 1
    assert seen >= 9


def test_sign_in_redirects_straight_to_github() -> None:
    """authentik's login UI auto-redirects only with exactly one source, NO user fields and no passwordless flow."""
    stage = next(
        e
        for _, d in blueprints().values()
        for e in d["entries"]
        if e["model"] == "authentik_stages_identification.identificationstage"
    )["attrs"]
    assert stage["user_fields"] == []
    assert len(stage["sources"]) == 1
    assert not stage.get("passwordless_flow")
    assert not stage.get("webauthn_stage")


def test_github_users_are_created_internal() -> None:
    """Source-created users default to `external`, which cannot open the authentik user portal."""
    stages = [
        e
        for _, d in blueprints().values()
        for e in d["entries"]
        if e["model"] == "authentik_stages_user_write.userwritestage"
    ]
    assert stages
    assert all(e["attrs"]["user_type"] == "internal" for e in stages)


def test_oidc_clients_match_their_consumers() -> None:
    """Client ids and issuers in the consumers' configs are the ones the blueprint defines."""
    clients = {
        e["attrs"]["client_id"]
        for _, d in blueprints().values()
        for e in d["entries"]
        if e["model"] == "authentik_providers_oauth2.oauth2provider"
    }
    assert clients == {"kubernetes", "argocd", "vault", "grafana"}
    argocd = (ROOT / "k8s/infra/controllers/argocd/values.yaml").read_text()
    assert "issuer: https://auth.ogizhelev.com/application/o/argocd/\n" in argocd
    assert "clientID: argocd" in argocd
    tfvars = (ROOT / "tofu/clusters/prod/talos_cluster.auto.tfvars").read_text()
    assert re.search(r'oidc_issuer\s*=\s*"https://auth\.ogizhelev\.com/application/o/kubernetes/"', tfvars)


@pytest.mark.parametrize("path", sorted((UNIT / "manifests").glob("*.yaml")), ids=lambda p: p.name)
def test_unit_manifests_are_namespaced_for_authentik(path: Path) -> None:
    for doc in yaml.safe_load_all(path.read_text()):
        if doc and doc["kind"] in {"ConfigMap", "HTTPRoute", "SealedSecret"}:
            assert doc["metadata"]["namespace"] == "authentik", path.name
