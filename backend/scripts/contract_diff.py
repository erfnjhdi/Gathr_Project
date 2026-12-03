"""Check that the current contract only ADDS to the frozen v1 contract.

python scripts/contract_diff.py         # prints the additions, exit 1 if anything breaks
python scripts/contract_diff.py --json  # same, machine readable

A client written against v1 must keep working, so the rules are:
- nothing v1 had may disappear (path, method, parameter, response status, property)
- types and value constraints of v1 things stay identical
- anything new on the request side (parameter, body property) must be optional
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "backend" / "contract" / "openapi_v1.json"
CURRENT = ROOT / "openapi.json"
METHODS = {"get", "post", "put", "patch", "delete"}
DOC_KEYS = {"description", "title", "examples", "example", "summary"}


def resolve(spec: dict, node: dict) -> dict:
    while "$ref" in node:
        target = spec
        for part in node["$ref"].lstrip("#/").split("/"):
            target = target[part]
        node = target
    return node


def strip_docs(node):
    if isinstance(node, dict):
        return {k: strip_docs(v) for k, v in node.items() if k not in DOC_KEYS}
    if isinstance(node, list):
        return [strip_docs(v) for v in node]
    return node


def compare_schema(old_spec, new_spec, old, new, where, request, out) -> None:
    old, new = resolve(old_spec, old), resolve(new_spec, new)
    if "anyOf" in old or "anyOf" in new or old.get("type") != "object" or "properties" not in old:
        # leaf, array or union: items recurse, everything else must be identical
        if old.get("type") == "array" and new.get("type") == "array":
            compare_schema(
                old_spec, new_spec, old["items"], new["items"], where + "[]", request, out
            )
            old = {k: v for k, v in old.items() if k != "items"}
            new = {k: v for k, v in new.items() if k != "items"}
        a = strip_docs(expand(old_spec, old))
        b = strip_docs(expand(new_spec, new))
        if a != b:
            out["breaking"].append(f"{where}: changed from {a} to {b}")
        return
    for name, prop in old["properties"].items():
        if name not in new.get("properties", {}):
            out["breaking"].append(f"{where}.{name}: property removed")
            continue
        compare_schema(
            old_spec, new_spec, prop, new["properties"][name], f"{where}.{name}", request, out
        )
    for name in new.get("properties", {}):
        if name in old["properties"]:
            continue
        out["added"].append(f"{where}.{name}: new property")
        if request and name in new.get("required", []):
            out["breaking"].append(f"{where}.{name}: new request property is required")
    if request:
        for name in set(new.get("required", [])) - set(old.get("required", [])):
            if name in old["properties"]:
                out["breaking"].append(f"{where}.{name}: became required")
    if old.get("additionalProperties") != new.get("additionalProperties"):
        out["breaking"].append(f"{where}: additionalProperties changed")


def expand(spec: dict, node):
    """Inline $refs so two schemas compare by meaning, not by name."""
    if isinstance(node, dict):
        node = resolve(spec, node) if "$ref" in node else node
        return {k: expand(spec, v) for k, v in node.items()}
    if isinstance(node, list):
        return [expand(spec, v) for v in node]
    return node


def body_schema(item: dict | None):
    if not item:
        return None
    return item.get("content", {}).get("application/json", {}).get("schema")


def diff(old: dict, new: dict) -> dict:
    out: dict = {"added": [], "breaking": []}
    for path, old_item in old["paths"].items():
        new_item = new["paths"].get(path)
        if new_item is None:
            out["breaking"].append(f"{path}: path removed")
            continue
        for method in METHODS & set(old_item):
            where = f"{method.upper()} {path}"
            if method not in new_item:
                out["breaking"].append(f"{where}: operation removed")
                continue
            compare_operation(old, new, old_item[method], new_item[method], where, out)
        for method in METHODS & (set(new_item) - set(old_item)):
            out["added"].append(f"{method.upper()} {path}: new operation")
    for path in set(new["paths"]) - set(old["paths"]):
        out["added"].append(f"{path}: new path")
    return out


def compare_operation(old_spec, new_spec, old_op, new_op, where, out) -> None:
    def keyed(spec, op):
        return {(p["name"], p["in"]): resolve(spec, p) for p in op.get("parameters", [])}

    old_params, new_params = keyed(old_spec, old_op), keyed(new_spec, new_op)
    for key, param in old_params.items():
        if key not in new_params:
            out["breaking"].append(f"{where}: parameter {key[0]} removed")
            continue
        a = strip_docs(expand(old_spec, param))
        b = strip_docs(expand(new_spec, new_params[key]))
        if a != b:
            out["breaking"].append(f"{where}: parameter {key[0]} changed")
    for key, param in new_params.items():
        if key in old_params:
            continue
        out["added"].append(f"{where}: new parameter {key[0]}")
        if param.get("required"):
            out["breaking"].append(f"{where}: new parameter {key[0]} is required")
    old_body, new_body = (
        body_schema(old_op.get("requestBody")),
        body_schema(new_op.get("requestBody")),
    )
    if old_body is not None:
        if new_body is None:
            out["breaking"].append(f"{where}: request body removed")
        else:
            compare_schema(old_spec, new_spec, old_body, new_body, f"{where} request", True, out)
    elif new_body is not None:
        out["breaking"].append(f"{where}: request body added")
    for status, response in old_op.get("responses", {}).items():
        other = new_op.get("responses", {}).get(status)
        if other is None:
            out["breaking"].append(f"{where}: response {status} removed")
            continue
        a, b = body_schema(resolve(old_spec, response)), body_schema(resolve(new_spec, other))
        if a is not None and b is not None:
            compare_schema(old_spec, new_spec, a, b, f"{where} {status}", False, out)
        elif a is not None:
            out["breaking"].append(f"{where}: response {status} lost its body")
    for status in set(new_op.get("responses", {})) - set(old_op.get("responses", {})):
        out["added"].append(f"{where}: new response {status}")


def main() -> int:
    old = json.loads(BASELINE.read_text())
    new = json.loads(CURRENT.read_text())
    result = diff(old, new)
    if "--json" in sys.argv:
        print(json.dumps(result, indent=2))
    else:
        print(f"Compared {BASELINE.name} (v1) with {CURRENT.name}")
        print(f"{len(result['added'])} addition(s):")
        for line in sorted(result["added"]):
            print(f"  + {line}")
        print(f"{len(result['breaking'])} breaking change(s):")
        for line in result["breaking"]:
            print(f"  ! {line}")
    return 1 if result["breaking"] else 0


if __name__ == "__main__":
    sys.exit(main())
