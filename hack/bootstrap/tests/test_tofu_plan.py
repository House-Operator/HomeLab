# pyright: basic
from __future__ import annotations

import json

from homelab_bootstrap import tofu_plan

CERT = "A" * 300

PLAN = {
    "resource_changes": [
        {
            "address": "local_sensitive_file.kubeconfig",
            "change": {"actions": ["create"], "before": None, "after": {"content": "x"}},
        },
        {
            "address": 'module.talos.proxmox_virtual_environment_vm.this["a"]',
            "change": {
                "actions": ["update"],
                "before": {
                    "cpu": [{"type": "host", "cores": 2}],
                    "startup": [{"order": 1, "up_delay": 90}],
                    "tags": ["x", "y"],
                    "name": "a",
                },
                "after": {
                    "cpu": [{"type": "x86-64-v2", "cores": 2}],
                    "startup": [],
                    "tags": ["x", "z"],
                    "name": "a",
                },
                "before_sensitive": {},
                "after_sensitive": {},
                "after_unknown": {},
            },
        },
        {
            "address": 'module.talos.talos_machine_configuration_apply.this["a"]',
            "action_reason": "replace_by_triggers",
            "change": {
                "actions": ["delete", "create"],
                "before": {"id": "m", "machine_configuration": "SECRET-OLD", "hash": CERT},
                "after": {"id": None, "machine_configuration": "SECRET-NEW", "hash": "h"},
                "before_sensitive": {"machine_configuration": True},
                "after_sensitive": {"machine_configuration": True},
                "after_unknown": {"id": True},
                "replace_paths": [["hash"]],
            },
        },
        {
            "address": "old.thing.gone",
            "action_reason": "delete_because_no_resource_config",
            "change": {"actions": ["delete"], "before": {"a": 1}, "after": None},
        },
        {"address": "data.read.me", "change": {"actions": ["read"], "after": {}}},
        {"address": "unchanged.thing", "change": {"actions": ["no-op"]}},
    ]
}


def test_summarize_lists_resources_and_changed_attributes() -> None:
    lines = tofu_plan.summarize(PLAN)
    assert lines[0] == "# local_sensitive_file.kubeconfig will be created"
    vm = lines[1 : lines.index(next(x for x in lines if "machine_configuration_apply" in x))]
    assert vm[0].endswith("will be updated in-place")
    assert '    cpu[0].type: "host" -> "x86-64-v2"' in vm
    assert '    startup: [{"order": 1, "up_delay": 90}] -> []' in vm
    assert '    tags[1]: "y" -> "z"' in vm
    assert not any("name" in line or "cores" in line for line in vm)  # unchanged: not shown
    assert (
        "# old.thing.gone will be destroyed (because it is no longer in the configuration)" in lines
    )
    assert "# data.read.me will be read" in lines
    assert not any("unchanged.thing" in line for line in lines)


def test_replacement_reason_unknown_values_and_forcing_attribute() -> None:
    lines = tofu_plan.summarize(PLAN)
    header = next(x for x in lines if "machine_configuration_apply" in x)
    assert header.endswith("will be replaced (because replace_triggered_by)")
    block = lines[lines.index(header) + 1 :]
    assert "    id: (changes) -> (known after apply)" in block
    assert "    machine_configuration: (sensitive value) -> (sensitive value)" in block
    hash_line = next(x for x in block if x.lstrip().startswith("hash"))
    assert hash_line.endswith("# forces replacement")


def test_sensitive_values_never_appear() -> None:
    text = "\n".join(tofu_plan.summarize(PLAN))
    assert "SECRET-OLD" not in text
    assert "SECRET-NEW" not in text


def test_long_values_are_truncated() -> None:
    assert any("…" in line and "chars)" in line for line in tofu_plan.summarize(PLAN))


def test_parse_tolerates_garbage() -> None:
    assert tofu_plan.parse("[]") == {}
    assert tofu_plan.summarize({}) == []
    assert tofu_plan.summarize(tofu_plan.parse(json.dumps(PLAN)))


def test_values_derived_from_secrets_are_not_leaked_when_unknown_or_nested() -> None:
    plan = {
        "resource_changes": [
            {
                "address": "x.y",
                "change": {
                    "actions": ["update"],
                    "before": {
                        "output": {"secret": "TOPSECRET", "n": 1},
                        "cfg": {"k": "S2", "n": 1},
                    },
                    "after": {"output": None, "cfg": {"k": "S3", "n": 2}},
                    "before_sensitive": {"cfg": {"k": True}},
                    "after_sensitive": {"cfg": {"k": True}},
                    "after_unknown": {"output": True},
                },
            }
        ]
    }
    text = "\n".join(tofu_plan.summarize(plan))
    assert "TOPSECRET" not in text
    assert "S2" not in text
    assert "S3" not in text
    assert "output: (changes) -> (known after apply)" in text
    assert "cfg.k: (sensitive value) -> (sensitive value)" in text
    assert "cfg.n: 1 -> 2" in text


def apply_resource(address: str, actions: list[str], node: str, config: object) -> dict:
    return {
        "address": address,
        "type": "talos_machine_configuration_apply",
        "change": {
            "actions": actions,
            "before": {},
            "after": {"node": node, "machine_configuration_input": config},
        },
    }


def test_machine_config_targets_are_the_reapplied_nodes_with_known_config() -> None:
    plan = {
        "resource_changes": [
            apply_resource("a.cp", ["update"], "10.0.0.1", "cfg-cp"),
            apply_resource("a.w0", ["delete", "create"], "10.0.0.2", "cfg-w0"),
            apply_resource("a.noop", ["no-op"], "10.0.0.3", "cfg"),
            apply_resource("a.unknown", ["update"], "10.0.0.4", None),
            {"address": "other.thing", "type": "proxmox_vm", "change": {"actions": ["update"]}},
        ]
    }
    assert [(t.address, t.node, t.config) for t in tofu_plan.machine_config_targets(plan)] == [
        ("a.cp", "10.0.0.1", "cfg-cp"),
        ("a.w0", "10.0.0.2", "cfg-w0"),
    ]


def test_mask_diff_line_keeps_structure_and_drops_material() -> None:
    assert tofu_plan.mask_diff_line("+    issuer: https://dex") == "+    issuer: https://dex"
    assert tofu_plan.mask_diff_line("-    token: abcdef") == "-    token: (hidden)"
    assert tofu_plan.mask_diff_line("+      crt: LS0tLS1C") == "+      crt: (hidden)"
    assert tofu_plan.mask_diff_line("+    ca: MIIB") == "+    ca: (hidden)"
    assert tofu_plan.mask_diff_line("+      " + "A" * 80) == "+      (hidden)"
    assert tofu_plan.mask_diff_line("+ -----BEGIN RSA PRIVATE KEY-----") == "+ (hidden)"
    assert tofu_plan.mask_diff_line("+      claim: email") == "+      claim: email"


def test_unresolved_configs_are_reported_not_silently_dropped() -> None:
    plan = {
        "resource_changes": [
            apply_resource("a.known", ["update"], "10.0.0.1", "cfg"),
            apply_resource("a.unknown", ["update"], "10.0.0.2", None),
            apply_resource("a.empty", ["update"], "10.0.0.3", ""),
            apply_resource("a.noop", ["no-op"], "10.0.0.4", None),
        ]
    }
    assert [t.address for t in tofu_plan.machine_config_targets(plan)] == ["a.known"]
    assert tofu_plan.unresolved_machine_configs(plan) == ["a.unknown", "a.empty"]
