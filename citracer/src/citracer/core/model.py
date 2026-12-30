from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import threading
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

_PRIMITIVE_TYPES = (str, int, float, bool)
_CANONICAL_CACHE_TLS = threading.local()


def _canonical_default(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): json_value(nested) for key, nested in value.items()}
    return str(value)


_CANONICAL_ENCODER = json.JSONEncoder(
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
    default=_canonical_default,
)
_ENCODE_STR = _CANONICAL_ENCODER.encode


class TraceContractError(ValueError):
    """Raised when collected evidence violates the trace input contract."""


@contextmanager
def canonical_json_cache() -> Iterator[dict[int, tuple[Any, tuple[bytes, ...]]]]:
    """Scope a per-thread cache of canonical UTF-8 JSON byte chunks keyed by object identity.

    Strong references to cached objects are kept until the scope exits so object
    IDs cannot be recycled while cached.
    """
    stack: list[dict[int, tuple[Any, tuple[bytes, ...]]]] | None = getattr(
        _CANONICAL_CACHE_TLS, "stack", None
    )
    if stack is None:
        stack = []
        _CANONICAL_CACHE_TLS.stack = stack
    if stack:
        yield stack[-1]
        return
    cache: dict[int, tuple[Any, tuple[bytes, ...]]] = {}
    stack.append(cache)
    try:
        yield cache
    finally:
        stack.pop()
        cache.clear()


def _active_canonical_cache() -> dict[int, tuple[Any, tuple[bytes, ...]]] | None:
    stack: list[dict[int, tuple[Any, tuple[bytes, ...]]]] | None = getattr(
        _CANONICAL_CACHE_TLS, "stack", None
    )
    return stack[-1] if stack else None


def put_cached_canonical_chunks(value: Any, chunks: tuple[bytes, ...]) -> None:
    cache = _active_canonical_cache()
    if cache is not None:
        cache[id(value)] = (value, chunks)


def canonical_json(value: Any) -> str:
    try:
        return _CANONICAL_ENCODER.encode(value)
    except TypeError:
        return _CANONICAL_ENCODER.encode(json_value(value))


def canonical_json_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def _encode_key_bytes(key: str) -> bytes:
    return _ENCODE_STR(key).encode("utf-8")


def iter_canonical_json_bytes(
    value: Any,
    *,
    cache_children: bool = False,
) -> Iterator[bytes]:
    """Yield UTF-8 canonical JSON byte chunks, reusing cached child sections."""
    cache = _active_canonical_cache()
    if cache is None:
        yield canonical_json_bytes(value)
        return
    entry = cache.get(id(value))
    if entry is not None and entry[0] is value:
        yield from entry[1]
        return
    if type(value) is dict and value:
        has_cached_child = cache_children
        all_str_keys = True
        for k, v in value.items():
            if type(k) is not str:
                all_str_keys = False
                break
            if not has_cached_child:
                child = cache.get(id(v))
                if child is not None and child[0] is v:
                    has_cached_child = True
        if all_str_keys and has_cached_child:
            yield b"{"
            first = True
            for k in sorted(value):
                if first:
                    first = False
                else:
                    yield b","
                yield _encode_key_bytes(k)
                yield b":"
                v = value[k]
                child = cache.get(id(v))
                if child is not None and child[0] is v:
                    yield from child[1]
                else:
                    v_bytes = canonical_json_bytes(v)
                    if cache_children and type(v) is dict:
                        cache[id(v)] = (v, (v_bytes,))
                    yield v_bytes
            yield b"}"
            return
    yield canonical_json_bytes(value)


def finalize_canonical_id(
    mapping_obj: dict[str, Any],
    id_field: str,
    prefix: str,
    *,
    length: int = 20,
) -> str:
    """Compute and assign ``mapping_obj[id_field]`` and cache the final canonical JSON chunks."""
    cache = _active_canonical_cache()
    if cache is None or any(type(k) is not str for k in mapping_obj):
        value_id = f"{prefix}:{digest(mapping_obj, length=length)}"
        mapping_obj[id_field] = value_id
        return value_id
    parts: dict[str, tuple[bytes, ...]] = {}
    for k, v in mapping_obj.items():
        kb = _encode_key_bytes(k) + b":"
        child = cache.get(id(v))
        if child is not None and child[0] is v:
            parts[k] = (kb, *child[1])
        else:
            parts[k] = (kb, canonical_json_bytes(v))
    hasher = hashlib.sha256()
    hasher.update(b"{")
    first = True
    for k in sorted(parts):
        if first:
            first = False
        else:
            hasher.update(b",")
        for chunk in parts[k]:
            hasher.update(chunk)
    hasher.update(b"}")
    value_id = f"{prefix}:{hasher.hexdigest()[:length]}"
    mapping_obj[id_field] = value_id
    parts[id_field] = (_encode_key_bytes(id_field) + b":" + _encode_key_bytes(value_id),)
    final_chunks: list[bytes] = [b"{"]
    first = True
    for k in sorted(parts):
        if first:
            first = False
        else:
            final_chunks.append(b",")
        final_chunks.extend(parts[k])
    final_chunks.append(b"}")
    cache[id(mapping_obj)] = (mapping_obj, tuple(final_chunks))
    return value_id


def digest(value: Any, length: int = 20) -> str:
    value_type = type(value)
    if value_type is bytes:
        return hashlib.sha256(value).hexdigest()[:length]
    if value_type is str or isinstance(value, str):
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]
    cache = _active_canonical_cache()
    if cache is not None:
        hasher = hashlib.sha256()
        for chunk in iter_canonical_json_bytes(value):
            hasher.update(chunk)
        return hasher.hexdigest()[:length]
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()[:length]


def json_value(value: Any) -> Any:
    value_type = type(value)
    if value is None or value_type is str or value_type is int or value_type is float or value_type is bool:
        return value
    if value_type is dict:
        return {
            key if type(key) is str else str(key): json_value(nested)
            for key, nested in value.items()
        }
    if value_type is list or value_type is tuple:
        return [json_value(nested) for nested in value]
    if isinstance(value, Mapping):
        return {str(key): json_value(nested) for key, nested in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(nested) for nested in value]
    if isinstance(value, _PRIMITIVE_TYPES):
        return value
    return str(value)


@dataclass
class GraphBuilder:
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    edges: dict[str, dict[str, Any]] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)

    def add_node(self, kind: str, identity: str, attributes: Mapping[str, Any]) -> str:
        node_id = f"{kind}:{digest(identity)}"
        payload = {"id": node_id, "kind": kind, "attributes": json_value(attributes)}
        existing = self.nodes.get(node_id)
        if existing is not None and existing != payload:
            raise TraceContractError(f"node identity collision for {node_id}")
        self.nodes[node_id] = payload
        return node_id

    def add_edge(
        self,
        source: str,
        target: str,
        relation: str,
        attributes: Mapping[str, Any] | None = None,
    ) -> str:
        nodes = self.nodes
        source_node = nodes.get(source)
        target_node = nodes.get(target)
        if source_node is None or target_node is None:
            raise TraceContractError("edge endpoint is not present in graph")
        from citracer.core.edge_semantics import build_edge_semantics

        semantics = build_edge_semantics(
            relation,
            str(source_node["kind"]),
            str(target_node["kind"]),
        )
        normalized_attrs = json_value(attributes) if attributes else {}
        identity = canonical_json([source, target, relation, normalized_attrs])
        edge_id = f"edge:{digest(identity)}"
        self.edges[edge_id] = {
            "id": edge_id,
            "source": source,
            "target": target,
            "relation": relation,
            "semantics": semantics,
            "attributes": normalized_attrs,
        }
        return edge_id

    def issue(self, code: str, **details: Any) -> None:
        self.issues.append({"code": code, "details": json_value(details)})

    def build(self, **extra: Any) -> dict[str, Any]:
        return {
            "nodes": sorted(self.nodes.values(), key=lambda node: node["id"]),
            "edges": sorted(self.edges.values(), key=lambda edge: edge["id"]),
            "issues": sorted(self.issues, key=canonical_json),
            **json_value(extra),
        }


def index_nodes(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(node["id"]): node for node in graph.get("nodes", [])}


def outgoing(graph: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    result: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for edge in graph.get("edges", []):
        result[str(edge["source"])].append(edge)
    for edges in result.values():
        edges.sort(key=lambda edge: (str(edge["relation"]), str(edge["target"])))
    return result
