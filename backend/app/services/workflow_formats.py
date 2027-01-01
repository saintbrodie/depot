"""Read ComfyUI workflow evidence without importing nodes or resolving references."""

import json
from pathlib import PurePosixPath
from typing import Any


MAX_WORKFLOW_BYTES = 2 * 1024 * 1024
WORKFLOW_REVISION = "2"
_MAX_NODES = 4096
_MAX_REFERENCES = 128
_MODEL_SUFFIXES = frozenset({".safetensors", ".ckpt", ".pt", ".pth", ".onnx", ".gguf", ".sft"})


def inspect_workflow(sample: bytes, *, complete: bool) -> dict[str, Any]:
    if len(sample) > MAX_WORKFLOW_BYTES:
        return {"status": "input_limit"}
    if not complete:
        return {"status": "pending"}
    try:
        value = json.loads(sample)
    except RecursionError:
        return {"status": "structure_limit"}
    except (ValueError, UnicodeError):
        return {"status": "invalid_json"}
    if not isinstance(value, dict) or not value:
        return {"status": "generic_json"}

    nodes = value.get("nodes")
    graph = isinstance(nodes, list) and bool(nodes) and isinstance(value.get("links"), list)
    if graph:
        if len(nodes) > _MAX_NODES:
            return {"status": "structure_limit"}
        if not all(
            isinstance(node, dict) and type(node.get("id")) in (int, str)
            and isinstance(node.get("type"), str) and node["type"].strip()
            for node in nodes
        ) or len({node["id"] for node in nodes}) != len(nodes):
            return {"status": "generic_json"}
        shape, type_key = "graph", "type"
    else:
        if not all(key.isdecimal() for key in value):
            return {"status": "generic_json"}
        if len(value) > _MAX_NODES:
            return {"status": "structure_limit"}
        nodes = list(value.values())
        if not all(
            isinstance(node, dict) and isinstance(node.get("class_type"), str)
            and node["class_type"].strip() and isinstance(node.get("inputs"), dict)
            for node in nodes
        ):
            return {"status": "generic_json"}
        shape, type_key = "api", "class_type"

    node_types: set[str] = set()
    model_names: set[str] = set()
    for node in nodes:
        if len(node_types) < _MAX_REFERENCES:
            node_types.add(node[type_key][:120])
        values = node.get("widgets_values", ()) if graph else node["inputs"].values()
        if graph and not isinstance(values, list):
            continue
        for value in values:
            if len(model_names) >= _MAX_REFERENCES:
                break
            if isinstance(value, str) and len(value) <= 1024:
                name = PurePosixPath(value.replace("\\", "/")).name
                if PurePosixPath(name).suffix.casefold() in _MODEL_SUFFIXES and all(c.isprintable() for c in name):
                    model_names.add(name[:160])
    return {
        "status": "recognized", "shape": shape, "node_count": len(nodes),
        "node_types": sorted(node_types), "model_names": sorted(model_names),
    }
