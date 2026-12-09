"""Turn `tofu show -json <plan>` into a short, safe-to-print list of what a plan will do.

Uses the machine-readable plan (`resource_changes`), never the human text. Sensitive values
(`before_sensitive` / `after_sensitive`) are replaced by a marker, unknown ones by
"(known after apply)", and long values are truncated.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

Json = Any
SENSITIVE = "(sensitive value)"
UNKNOWN = "(known after apply)"
MAX_LINE = 140

REASONS = {
    "replace_because_cannot_update": "an attribute can't be updated in place",
    "replace_because_tainted": "it is tainted",
    "replace_by_request": "replacement was requested",
    "replace_by_triggers": "replace_triggered_by",
    "delete_because_no_resource_config": "it is no longer in the configuration",
    "delete_because_count_index": "its count index went away",
    "delete_because_each_key": "its for_each key went away",
}


def verb(actions: list[str]) -> str:
    if actions in (["delete", "create"], ["create", "delete"]):
        return "replaced"
    names = {
        "create": "created",
        "update": "updated in-place",
        "delete": "destroyed",
        "read": "read",
        "forget": "forgotten",
    }
    return " + ".join(names.get(action, action) for action in actions)


def shorten(text: str, limit: int = MAX_LINE) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}… ({len(text)} chars)"


def mask(value: Json, marks: Json) -> Json:
    """`value` with every sensitive part (per tofu's `*_sensitive` mirror structure) hidden."""
    if marks is True:
        return SENSITIVE
    if isinstance(value, dict):
        items = cast(dict[str, Json], value)
        return {key: mask(item, child(marks, key)) for key, item in items.items()}
    if isinstance(value, list):
        return [mask(item, child(marks, i)) for i, item in enumerate(cast(list[Json], value))]
    return value


def show(value: Json, marks: Json = None) -> str:
    text = json.dumps(mask(value, marks), sort_keys=True, ensure_ascii=False)
    return text.replace(f'"{SENSITIVE}"', SENSITIVE)


def child(marks: Json, key: str | int) -> Json:
    """The sensitivity / unknown marker for one element; `True` covers the whole subtree."""
    if marks is True:
        return True
    if isinstance(marks, dict) and isinstance(key, str):
        return cast(dict[str, Json], marks).get(key)
    if isinstance(marks, list) and isinstance(key, int) and key < len(cast(list[Json], marks)):
        return cast(list[Json], marks)[key]
    return None


def attribute_changes(
    path: str, before: Json, after: Json, *, before_marks: Json, after_marks: Json, unknown: Json
) -> list[str]:
    """`path: old -> new` for every leaf that differs, recursing through objects and lists."""
    if unknown is True:
        # The old value is deliberately not shown: tofu does not always mark values derived
        # from a secret as sensitive, and "will change" is what matters for a review.
        return [f"{path}: (changes) -> {UNKNOWN}"]
    if isinstance(before, dict) and isinstance(after, dict):
        before_map, after_map = cast(dict[str, Json], before), cast(dict[str, Json], after)
        changes: list[str] = []
        for key in sorted(before_map.keys() | after_map.keys()):
            changes += attribute_changes(
                f"{path}.{key}" if path else key,
                before_map.get(key),
                after_map.get(key),
                before_marks=child(before_marks, key),
                after_marks=child(after_marks, key),
                unknown=child(unknown, key),
            )
        return changes
    if (
        isinstance(before, list)
        and isinstance(after, list)
        and len(cast(list[Json], before)) == len(cast(list[Json], after))
    ):
        before_list, after_list = cast(list[Json], before), cast(list[Json], after)
        changes = []
        for index, (old, new) in enumerate(zip(before_list, after_list, strict=True)):
            changes += attribute_changes(
                f"{path}[{index}]",
                old,
                new,
                before_marks=child(before_marks, index),
                after_marks=child(after_marks, index),
                unknown=child(unknown, index),
            )
        return changes
    if before == after:
        return []
    return [f"{path}: {show(before, before_marks)} -> {show(after, after_marks)}"]


def summarize(plan: dict[str, Json]) -> list[str]:
    """One line per resource the plan touches, plus the changed attributes for update/replace."""
    lines: list[str] = []
    for resource in cast(list[dict[str, Json]], plan.get("resource_changes") or []):
        change = cast(dict[str, Json], resource["change"])
        actions = cast(list[str], change["actions"])
        if actions in (["no-op"], []):
            continue
        header = f"# {resource['address']} will be {verb(actions)}"
        reason = REASONS.get(str(resource.get("action_reason") or ""))
        lines.append(f"{header} (because {reason})" if reason else header)
        if "update" in actions or verb(actions) == "replaced":
            paths = cast(list[list[Json]], change.get("replace_paths") or [])
            forcing = {".".join(map(str, path)) for path in paths}
            for entry in attribute_changes(
                "",
                change.get("before"),
                change.get("after"),
                before_marks=change.get("before_sensitive"),
                after_marks=change.get("after_sensitive"),
                unknown=change.get("after_unknown"),
            ):
                name = entry.split(":", 1)[0]
                note = "  # forces replacement" if name in forcing else ""
                lines.append(shorten(f"    {entry}") + note)
    return lines


def parse(show_json: str) -> dict[str, Json]:
    parsed = json.loads(show_json)
    return cast(dict[str, Json], parsed) if isinstance(parsed, dict) else {}


APPLY_TYPE = "talos_machine_configuration_apply"
MASKED_KEY_MARKERS = ("key", "token", "secret", "password", "crt", "certificate")
LONG_VALUE = 60


@dataclass(frozen=True)
class MachineConfigTarget:
    address: str
    node: str
    config: str


def reapplied_nodes(plan: dict[str, Json]) -> list[tuple[str, str, str | None]]:
    """(address, node, config) for each machine-config apply the plan will run; `config` is
    None when it is only known after apply (e.g. talos_version or the machine secrets change)."""
    nodes: list[tuple[str, str, str | None]] = []
    for resource in cast(list[dict[str, Json]], plan.get("resource_changes") or []):
        change = cast(dict[str, Json], resource["change"])
        actions = cast(list[str], change["actions"])
        if resource.get("type") != APPLY_TYPE or not {"update", "create"} & set(actions):
            continue
        after = cast(dict[str, Json], change.get("after") or {})
        node, config = after.get("node"), after.get("machine_configuration_input")
        known = isinstance(config, str) and bool(config)
        nodes.append((str(resource["address"]), str(node or ""), config if known else None))
    return nodes


def machine_config_targets(plan: dict[str, Json]) -> list[MachineConfigTarget]:
    """Nodes whose machine config the plan will (re)apply, with the config it will send."""
    return [
        MachineConfigTarget(address, node, config)
        for address, node, config in reapplied_nodes(plan)
        if node and config
    ]


def unresolved_machine_configs(plan: dict[str, Json]) -> list[str]:
    """Addresses of re-applied nodes whose config the plan cannot show (known after apply)."""
    return [address for address, node, config in reapplied_nodes(plan) if not (node and config)]


def mask_diff_line(line: str) -> str:
    """Keep a machine-config diff line readable but drop key/token/certificate material."""
    body = (line[1:] if line[:1] in "+-" else line).lstrip()
    key, separator, _ = body.partition(":")
    name = key.strip().lower()
    if separator and (name == "ca" or any(marker in name for marker in MASKED_KEY_MARKERS)):
        return f"{line[: len(line) - len(body)]}{key}: (hidden)"
    if (" " not in body and len(body) > LONG_VALUE) or "PRIVATE KEY" in body:
        return f"{line[: len(line) - len(body)]}(hidden)"
    return line
