"""Round-trip YAML (ruamel.yaml): comments, key order and quoting survive a rewrite.

Documents are ruamel nodes (`dict`/`list` subclasses); the helpers below give typed,
null-safe access without assuming any particular shape.
"""

from __future__ import annotations

from collections.abc import Sequence
from io import StringIO
from pathlib import Path
from typing import Any, cast

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

__all__ = [
    "YAMLError",
    "YamlMapping",
    "alternative",
    "as_list",
    "as_mapping",
    "delete_in",
    "dump_documents",
    "get_in",
    "is_kind",
    "load_documents",
    "new_mapping",
    "parse_documents",
    "set_in",
    "write_documents",
]

type YamlMapping = dict[str, Any]

LONG_LINE_WIDTH = 4096


def _yaml() -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = LONG_LINE_WIDTH  # never re-wrap long strings
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def parse_documents(text: str) -> list[Any]:
    """All non-empty documents of a YAML stream."""
    documents = _yaml().load_all(text)  # pyright: ignore[reportUnknownMemberType] (ruamel: stream unannotated)
    return [document for document in documents if document is not None]


def load_documents(path: Path) -> list[Any]:
    return parse_documents(path.read_text(encoding="utf-8"))


def dump_documents(documents: Sequence[Any]) -> str:
    stream = StringIO()
    _yaml().dump_all(list(documents), stream)  # pyright: ignore[reportUnknownMemberType] (ruamel: stream unannotated)
    return stream.getvalue()


def write_documents(path: Path, documents: Sequence[Any]) -> None:
    path.write_text(dump_documents(documents), encoding="utf-8")


def new_mapping() -> YamlMapping:
    """An empty mapping that keeps comments and key order when dumped."""
    return cast("YamlMapping", CommentedMap())


def as_mapping(node: object) -> YamlMapping | None:
    return cast("YamlMapping", node) if isinstance(node, dict) else None


def as_list(node: object) -> list[Any] | None:
    return cast("list[Any]", node) if isinstance(node, list) else None


def get_in(node: object, *keys: str) -> Any:
    """`node[k1][k2]...`, or None as soon as a level is missing or not a mapping."""
    current: Any = node
    for key in keys:
        mapping = as_mapping(current)
        if mapping is None:
            return None
        current = mapping.get(key)
    return current


def set_in(mapping: YamlMapping, keys: Sequence[str], value: object) -> None:
    """Set a nested key, creating (or replacing non-mapping) intermediate levels."""
    *parents, last = keys
    current = mapping
    for key in parents:
        child = as_mapping(current.get(key))
        if child is None:
            child = new_mapping()
            current[key] = child
        current = child
    current[last] = value


def delete_in(node: object, *keys: str) -> bool:
    """Delete a nested key if present; report whether anything was removed. A comment
    attached to the deleted entry goes with it."""
    *parents, last = keys
    parent = as_mapping(get_in(node, *parents))
    if parent is None or last not in parent:
        return False
    del parent[last]
    return True


def is_kind(document: object, kind: str) -> bool:
    return get_in(document, "kind") == kind


def alternative(*values: object) -> Any:
    """The first value that is neither null nor false (yq's `a // b`)."""
    for value in values:
        if value is not None and value is not False:
            return value
    return None
