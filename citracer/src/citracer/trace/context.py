from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from citracer.core.model import (
    _active_canonical_cache,
    canonical_json_bytes,
    digest,
    iter_canonical_json_bytes,
    json_value,
    put_cached_canonical_chunks,
)

CONTEXT_SNAPSHOT_SCHEMA_VERSION = "citracer-context-snapshot-v1"
SENSITIVE_NAME = re.compile(
    r"(?:^|[_-])(password|passfile|passphrase|secret|token|credential|api[_-]?key|conninfo|sslkey|private[_-]?key)(?:$|[_-])",
    re.IGNORECASE,
)
_PRIMITIVE_TYPES = (str, int, float, bool)
_SCALAR_TYPES = {str, int, float, bool, type(None)}
_SAFE_CONTEXT_KEYS = frozenset({
    "name", "setting", "unit", "source", "context", "pending_restart", "vartype",
    "value", "node_role", "logical_region", "server_version", "server_version_num",
    "system_identifier", "database", "extensions", "extname", "extversion", "version",
    "postgres_settings_by_scope", "citus_settings_by_scope", "target_backends",
    "node_snapshots", "fdw_options", "topology", "schema_fingerprints",
    "software_versions", "environment_ref", "hardware_configuration", "dataset",
    "node_identity", "instrumentation", "external_context", "declared_session_overrides",
    "availability", "measurement_kind", "attribution", "sampled_at_unix", "nodes",
    "local_groups", "partitions", "shards", "placements", "colocations",
    "nodeid", "groupid", "nodename", "nodeport", "noderack", "hasmetadata",
    "isactive", "noderole", "nodecluster", "metadatasynced", "shouldhaveshards",
    "shardid", "shardstorage", "shardminvalue", "shardmaxvalue", "shardstate",
    "shardlength", "placementid", "logicalrelid", "partmethod", "partkey",
    "colocationid", "repmodel", "shardcount", "replicationfactor", "distributioncolumntype",
    "distributioncolumncollation", "stable", "sampled_link_capacity",
    "negotiated_speed_mbps", "reason_code", "failed_node_ids", "servers",
    "foreign_tables", "user_mappings", "server_name", "relation", "options",
    "user_name", "enable_async_append",
})


def build_context_snapshot(document: Mapping[str, Any]) -> dict[str, Any]:
    state = mapping(document.get("execution_state"))
    raw = mapping(state.get("context"))
    target_settings = json_value(raw.get("target_backend_settings") or {})
    topology = json_value(raw.get("topology") or {})
    configuration = mapping(raw.get("configuration"))

    postgres_nodes = mapping(raw.get("postgres_nodes"))
    postgres_settings_by_scope = {
        "target_backends": target_settings,
        "node_snapshots": settings_from_nodes(postgres_nodes),
    }
    hardware = mapping(raw.get("hardware"))
    environment_ref = json_value(hardware.get("inventory_id"))
    content = {
        "postgres_settings_by_scope": postgres_settings_by_scope,
        "citus_settings_by_scope": citus_settings(postgres_settings_by_scope),
        "fdw_options": json_value(
            raw.get("fdw_options")
            or configuration.get("fdw_options")
            or {}
        ),
        "topology": topology,
        "schema_fingerprints": json_value(
            raw.get("schema_fingerprints")
            or raw.get("catalog")
            or {}
        ),
        "software_versions": json_value(
            raw.get("versions") or versions_from_nodes(postgres_nodes)
        ),
        "environment_ref": environment_ref,
        "hardware_configuration": hardware_configuration(hardware),
        "dataset": json_value(raw.get("dataset") or {}),
        "node_identity": stable_node_context(postgres_nodes),
        "instrumentation": json_value(raw.get("instrumentation") or {}),
        "external_context": json_value(
            raw.get("external_context")
            or configuration.get("external_context")
            or {}
        ),
        "declared_session_overrides": json_value(
            raw.get("declared_session_settings")
            or configuration.get("session_settings")
            or {}
        ),
    }
    content = redact_context(content)
    collection = {
        "postgres_settings": availability_record(postgres_settings_by_scope),
        "fdw_options": availability_record(content["fdw_options"]),
        "topology": availability_record(topology),
        "software_versions": availability_record(content["software_versions"]),
        "hardware_configuration": availability_record(
            content["hardware_configuration"]
        ),
    }
    required_collection = {
        key: collection[key]
        for key in (
            "postgres_settings",
            "fdw_options",
            "topology",
            "software_versions",
        )
    }
    observed_sections = sum(
        item["availability"] == "observed" for item in required_collection.values()
    )
    if observed_sections == len(required_collection):
        availability = "observed"
    elif observed_sections:
        availability = "partial"
    else:
        availability = "unavailable"
    content_bytes = canonical_json_bytes(content)
    context_id = f"context:{digest(content_bytes)}"
    snapshot = {
        "schema_version": CONTEXT_SNAPSHOT_SCHEMA_VERSION,
        "context_id": context_id,
        "availability": availability,
        "content": content,
        "collection": collection,
        "redaction": {
            "secrets_retained": False,
            "policy": "collector_and_snapshot_redaction_before_storage",
        },
    }
    cache = _active_canonical_cache()
    if cache is not None:
        cache[id(content)] = (content, (content_bytes,))
        snap_chunks = tuple(iter_canonical_json_bytes(snapshot))
        cache.pop(id(content), None)
        put_cached_canonical_chunks(snapshot, snap_chunks)
    return snapshot


def versions_from_nodes(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for node_id, node in value.items():
        if not isinstance(node, Mapping):
            continue
        metadata = mapping(node.get("metadata"))
        extensions = metadata.get("extensions")
        result[str(node_id)] = {
            "server_version": metadata.get("server_version"),
            "server_version_num": metadata.get("server_version_num"),
            "extensions": json_value(extensions or []),
        }
    return result


def settings_from_nodes(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for node_id, node in value.items():
        if not isinstance(node, Mapping):
            continue
        metadata = mapping(node.get("metadata"))
        settings = metadata.get("effective_settings")
        if settings:
            result[str(node_id)] = normalized_settings(settings)
    return result


def normalized_settings(value: Any) -> Any:
    """Key pg_settings records by name so context paths survive list changes."""
    if type(value) is not list and not isinstance(value, list):
        return json_value(value)
    result: dict[str, Any] = {}
    unnamed: list[Any] = []
    scalars = _SCALAR_TYPES
    for item in value:
        item_type = type(item)
        if item_type is dict:
            raw_name = item.get("name")
            if not raw_name:
                unnamed.append(json_value(item))
                continue
            record: dict[str, Any] = {}
            for key, field in item.items():
                key_str = key if type(key) is str else str(key)
                if key_str == "name":
                    continue
                record[key_str] = field if type(field) in scalars else json_value(field)
            result[raw_name if type(raw_name) is str else str(raw_name)] = record
        elif isinstance(item, Mapping) and item.get("name"):
            record = {str(key): json_value(field) for key, field in item.items()}
            name = str(record.pop("name"))
            result[name] = record
        else:
            unnamed.append(json_value(item))
    if unnamed:
        result["_unnamed"] = unnamed
    return dict(sorted(result.items()))


def hardware_configuration(value: Any) -> dict[str, Any]:
    """Return a compact capacity projection suitable for value-only diffs.

    Collection timestamps, current CPU frequency and interface state are omitted.
    Negotiated link speed is retained in a separately named sampled section because
    it can materially change the execution environment without being immutable
    hardware identity.
    """
    hardware = mapping(value)
    nodes = mapping(hardware.get("nodes"))
    if not nodes:
        return {}
    projected_nodes: dict[str, Any] = {}
    for node_id, raw_inventory in sorted(nodes.items()):
        inventory = mapping(raw_inventory)
        projected: dict[str, Any] = {
            "stable": json_value(inventory.get("stable") or {}),
        }
        sampled_network = mapping(mapping(inventory.get("sampled_state")).get("network"))
        interfaces = sampled_network.get("interfaces")
        if isinstance(interfaces, list):
            link_capacity: dict[str, Any] = {}
            for raw_interface in interfaces:
                interface = mapping(raw_interface)
                name = str(interface.get("name") or "")
                if not name:
                    continue
                link_capacity[name] = {
                    "negotiated_speed_mbps": interface.get(
                        "negotiated_speed_mbps"
                    ),
                    "availability": interface.get("speed_availability"),
                    "reason_code": interface.get("speed_reason_code"),
                }
            if link_capacity:
                projected["sampled_link_capacity"] = link_capacity
        projected_nodes[str(node_id)] = projected
    return {
        "availability": hardware.get("availability"),
        "nodes": projected_nodes,
        "failed_node_ids": sorted(
            str(node_id) for node_id in mapping(hardware.get("failures"))
        ),
    }


def stable_node_context(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for node_id, node in value.items():
        if not isinstance(node, Mapping):
            continue
        metadata = mapping(node.get("metadata"))
        result[str(node_id)] = {
            "node_role": node.get("node_role"),
            "logical_region": node.get("logical_region"),
            "server_version": metadata.get("server_version"),
            "server_version_num": metadata.get("server_version_num"),
            "system_identifier": metadata.get("system_identifier"),
            "database": metadata.get("database"),
            "extensions": json_value(metadata.get("extensions") or []),
        }
    return result


def context_reference(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "context_id": snapshot.get("context_id"),
        "snapshot_ref": "context_snapshot",
        "availability": snapshot.get("availability"),
    }


def citus_settings(target_settings: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    collect_citus_settings(target_settings, result, path="")
    return dict(sorted(result.items()))


def collect_citus_settings(value: Any, result: dict[str, Any], *, path: str) -> None:
    value_type = type(value)
    scalars = _SCALAR_TYPES
    if value_type is dict or (value_type not in scalars and isinstance(value, Mapping)):
        for key, item in value.items():
            key_str = key if type(key) is str else str(key)
            is_citus = key_str.startswith("citus.")
            item_type = type(item)
            if item_type is dict or item_type is list:
                is_container = True
            elif item_type in scalars:
                is_container = False
            else:
                is_container = isinstance(item, (Mapping, list))
            if not is_citus and not is_container:
                continue
            item_path = f"{path}.{key_str}" if path else key_str
            if is_citus:
                result[item_path] = json_value(item)
            if is_container:
                collect_citus_settings(item, result, path=item_path)
        return
    if value_type is list or (value_type not in scalars and isinstance(value, list)):
        for index, item in enumerate(value):
            item_type = type(item)
            if item_type in scalars:
                continue
            is_mapping = item_type is dict or isinstance(item, Mapping)
            if not is_mapping and item_type is not list and not isinstance(item, list):
                continue
            item_path = f"{path}[{index}]"
            if is_mapping:
                name = item.get("name")
                if name and (
                    name.startswith("citus.")
                    if type(name) is str
                    else str(name).startswith("citus.")
                ):
                    result[item_path] = json_value(item)
            collect_citus_settings(item, result, path=item_path)


def availability_record(value: Any) -> dict[str, Any]:
    available = has_context_value(value)
    return {
        "availability": "observed" if available else "unavailable",
        "reason_code": None if available else "not_collected_or_not_exposed",
    }


def redact_context(value: Any, *, key: str | None = None) -> Any:
    if key and key not in _SAFE_CONTEXT_KEYS and sensitive_name(key):
        return "[REDACTED]"
    value_type = type(value)
    if value_type is str:
        if "=" in value:
            option_name, option_value = value.split("=", 1)
            if option_name not in _SAFE_CONTEXT_KEYS and sensitive_name(option_name):
                return f"{option_name}=[REDACTED]"
            return f"{option_name}={option_value}"
        return value
    if value is None or value_type is int or value_type is float or value_type is bool:
        return value
    if value_type is dict:
        raw_name = value.get("name")
        if raw_name:
            name_str = raw_name if type(raw_name) is str else str(raw_name)
            sensitive_record = (
                name_str not in _SAFE_CONTEXT_KEYS and sensitive_name(name_str)
            )
        else:
            sensitive_record = False
        safe_keys = _SAFE_CONTEXT_KEYS
        out: dict[str, Any] = {}
        for item_key, item in value.items():
            key_str = item_key if type(item_key) is str else str(item_key)
            if sensitive_record and (key_str == "setting" or key_str == "value"):
                out[key_str] = "[REDACTED]"
            else:
                item_type = type(item)
                if item_type is str:
                    if key_str not in safe_keys and sensitive_name(key_str):
                        out[key_str] = "[REDACTED]"
                    elif "=" in item:
                        opt_name, opt_val = item.split("=", 1)
                        if opt_name not in safe_keys and sensitive_name(opt_name):
                            out[key_str] = f"{opt_name}=[REDACTED]"
                        else:
                            out[key_str] = item
                    else:
                        out[key_str] = item
                elif item is None or item_type is int or item_type is float or item_type is bool:
                    if key_str not in safe_keys and sensitive_name(key_str):
                        out[key_str] = "[REDACTED]"
                    else:
                        out[key_str] = item
                else:
                    out[key_str] = redact_context(item, key=key_str)
        return out
    if value_type is list:
        return [redact_context(item) for item in value]
    if isinstance(value, Mapping):
        raw_name = value.get("name")
        sensitive_record = sensitive_name(raw_name if type(raw_name) is str else str(raw_name)) if raw_name else False
        out = {}
        for item_key, item in value.items():
            key_str = item_key if type(item_key) is str else str(item_key)
            if sensitive_record and (key_str == "setting" or key_str == "value"):
                out[key_str] = "[REDACTED]"
            else:
                out[key_str] = redact_context(item, key=key_str)
        return out
    if isinstance(value, list):
        return [redact_context(item) for item in value]
    if isinstance(value, str):
        if "=" in value:
            option_name, option_value = value.split("=", 1)
            if sensitive_name(option_name):
                return f"{option_name}=[REDACTED]"
            return f"{option_name}={option_value}"
        return value
    if isinstance(value, _PRIMITIVE_TYPES):
        return value
    return json_value(value)


@lru_cache(maxsize=4096)
def sensitive_name(value: str) -> bool:
    return bool(SENSITIVE_NAME.search(value))


def has_context_value(value: Any) -> bool:
    value_type = type(value)
    if value_type is dict or isinstance(value, Mapping):
        return any(has_context_value(item) for item in value.values())
    if value_type is list or isinstance(value, list):
        return any(has_context_value(item) for item in value)
    return value is not None and value != ""


def mapping(value: Any) -> Mapping[str, Any]:
    if type(value) is dict:
        return value
    return value if isinstance(value, Mapping) else {}
