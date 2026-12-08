"""JSON helpers for LLM output: pull the JSON out of a reply, repair small mistakes, and check it
against the subset of JSON Schema the prompts use (type, properties, required, items, enum)."""

from __future__ import annotations

import json
import re
from typing import Any


def extract_json(text: str) -> Any:
    """Parse the first complete JSON object or array in `text` (code fences and prose allowed)."""
    if text is None:
        raise ValueError("empty reply")
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    candidates = [fence.group(1)] if fence else []
    candidates.append(text)
    for cand in candidates:
        cand = cand.strip()
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass
        block = _balanced_block(cand)
        if block is None:
            continue
        for attempt in (block, _repair(block)):
            try:
                return json.loads(attempt)
            except json.JSONDecodeError:
                continue
    raise ValueError(f"no parseable JSON in reply: {text[:300]!r}")


def _balanced_block(text: str) -> str | None:
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        return None
    start = min(starts)
    open_ch = text[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0 and ch == close_ch:
                return text[start:i + 1]
    return text[start:]  # truncated: let _repair try


def _repair(block: str) -> str:
    s = re.sub(r",\s*([}\]])", r"\1", block)  # trailing commas
    s = s.replace("“", '"').replace("”", '"')
    # close unbalanced brackets of a truncated reply
    stack: list[str] = []
    in_str = esc = False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    if in_str:
        s += '"'
    return s + "".join(reversed(stack))


def validate(data: Any, schema: dict, path: str = "$") -> list[str]:
    """Errors for `data` against a JSON-Schema subset. Empty list means valid."""
    errors: list[str] = []
    typ = schema.get("type")
    types = typ if isinstance(typ, list) else [typ] if typ else []
    py = {
        "object": dict, "array": list, "string": str, "integer": int,
        "number": (int, float), "boolean": bool, "null": type(None),
    }
    if types and not any(isinstance(data, py[t]) and not (t in ("integer", "number") and isinstance(data, bool)) for t in types):
        return [f"{path}: expected {'/'.join(types)}, got {type(data).__name__}"]
    if "enum" in schema and data not in schema["enum"]:
        errors.append(f"{path}: {data!r} not in {schema['enum']}")
    if isinstance(data, dict):
        for key in schema.get("required", []):
            if key not in data:
                errors.append(f"{path}: missing {key!r}")
        for key, sub in schema.get("properties", {}).items():
            if key in data:
                errors.extend(validate(data[key], sub, f"{path}.{key}"))
    if isinstance(data, list) and "items" in schema:
        for i, item in enumerate(data):
            errors.extend(validate(item, schema["items"], f"{path}[{i}]"))
            if len(errors) > 20:
                break
    return errors


def strictify(schema: dict) -> dict:
    """A copy with additionalProperties: false and every property required, on every object
    (the form structured-output endpoints accept). Optional fields become nullable."""
    s = json.loads(json.dumps(schema))

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "object" or "properties" in node:
            props = node.get("properties", {})
            required = set(node.get("required", []))
            for key, sub in props.items():
                if key not in required and isinstance(sub, dict) and "type" in sub:
                    t = sub["type"]
                    if isinstance(t, str) and t != "null":
                        sub["type"] = [t, "null"]
                walk(sub)
            node["required"] = list(props.keys())
            node["additionalProperties"] = False
        if "items" in node:
            walk(node["items"])
        for key in ("anyOf", "oneOf"):
            for sub in node.get(key, []):
                walk(sub)

    walk(s)
    return s
