"""Constraint-aware synthesis of documented request values.

Every synthesized value is validated against the same schema subset the suite
validator enforces. Supported: examples, valid defaults, ``const``, enums,
inclusive and exclusive numeric bounds (OpenAPI 3.0 and 3.1 forms),
``multipleOf``, string lengths, ``uuid``/``date``/``date-time``/``email``
formats, required properties, ``minProperties``, array sizes, ``uniqueItems``,
nesting, nullability and ``allOf``/``anyOf``/``oneOf`` composition.

Deliberately not generated: ``pattern`` without an example (regular expressions
are never evaluated), credential fields, and ``uri`` values (a generated URL can
make the target call an arbitrary host). Those inputs require an example or a
declared fixture, and the caller marks the case accordingly.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.agents.suite_review import UNSUPPORTED_SCHEMA_KEYWORDS, _schema_errors, exclusive_bound

SENSITIVE_NAMES = frozenset({"password", "passwd", "secret", "token", "access_token", "refresh_token", "api_key",
                             "apikey", "client_secret", "authorization", "cookie", "x-api-key"})
_FORMAT_VALUES = {"uuid": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "date": "2024-01-15",
                  "date-time": "2024-01-15T10:30:00Z", "email": "user@example.com"}
_COMPOSITION = ("allOf", "anyOf", "oneOf")
MAX_DEPTH = 8


@dataclass
class Synthesis:
    value: Any = None
    ok: bool = True
    reason: str | None = None
    source: str = "generated"
    fixtures: list[str] = field(default_factory=list)


def _fail(reason: str, fixture: str | None = None) -> Synthesis:
    return Synthesis(ok=False, reason=reason, fixtures=[fixture] if fixture else [])


def _valid(value: Any, schema: dict, name: str) -> bool:
    return not _schema_errors(value, schema, name)


def merge_schemas(*schemas: dict) -> dict:
    """Shallow merge for composition: properties merged, required united, later keys win."""
    merged: dict = {}
    for schema in schemas:
        for key, value in schema.items():
            if key == "properties" and isinstance(value, dict):
                merged["properties"] = {**merged.get("properties", {}), **value}
            elif key == "required" and isinstance(value, list):
                merged["required"] = list(dict.fromkeys(merged.get("required", []) + value))
            else:
                merged[key] = value
    return merged


def _documented_candidate(schema: dict, name: str) -> Synthesis | None:
    candidates = []
    if "const" in schema:
        candidates.append(("const", schema["const"]))
    if "example" in schema:
        candidates.append(("example", schema["example"]))
    if isinstance(schema.get("examples"), list) and schema["examples"]:
        candidates.append(("example", schema["examples"][0]))
    if "default" in schema:
        candidates.append(("default", schema["default"]))
    for source, value in candidates:
        if value is not None and _valid(value, schema, name):
            return Synthesis(value=value, source=source)
    return None


def _numeric(schema: dict, integer: bool) -> tuple[Any, str | None]:
    low, low_exclusive = exclusive_bound(schema, "minimum", "exclusiveMinimum")
    high, high_exclusive = exclusive_bound(schema, "maximum", "exclusiveMaximum")
    if integer:
        lo = None if low is None else (math.floor(low) + 1 if low_exclusive else math.ceil(low))
        hi = None if high is None else (math.ceil(high) - 1 if high_exclusive else math.floor(high))
    else:
        lo, hi = low, high
        if low is not None and low_exclusive:
            lo = (low + high) / 2 if high is not None else low + 1
        if high is not None and high_exclusive and (lo is None or lo >= high):
            hi = (lo + high) / 2 if lo is not None else high - 1
    start = lo if lo is not None else (min(hi, 1) if hi is not None else 1)
    multiple = schema.get("multipleOf")
    if isinstance(multiple, (int, float)) and not isinstance(multiple, bool) and multiple > 0:
        start = math.ceil(start / multiple) * multiple
        if integer and not float(start).is_integer():
            return None, "no integer multiple satisfies the documented constraints"
    if hi is not None and start > hi:
        return None, "the documented numeric bounds are empty"
    return (int(start) if integer else start), None


def _distinct(element: Any, count: int, item_schema: dict) -> list | None:
    """``count`` distinct valid items for ``uniqueItems`` arrays, or ``None``."""
    pool = [v for v in item_schema.get("enum") or [] if v is not None]
    if len(pool) >= count:
        return pool[:count]
    values = [element]
    for index in range(1, count * 4):
        if len(values) == count:
            break
        if isinstance(element, bool):
            candidate = not element
        elif isinstance(element, (int, float)):
            step = item_schema.get("multipleOf") or 1
            candidate = element + index * step
        elif isinstance(element, str):
            candidate = (element[:-len(str(index))] if len(element) > len(str(index)) else element) + str(index)
        else:
            return None
        if candidate not in values and _valid(candidate, item_schema, "item"):
            values.append(candidate)
    return values if len(values) == count else None


def synthesize(schema: dict | None, name: str = "value", *, depth: int = 0) -> Synthesis:
    """Return a valid value for ``schema`` or an explanation why none can be generated."""
    if not isinstance(schema, dict):
        return _fail(f"{name} has no usable schema", name)
    if depth > MAX_DEPTH:
        return _fail(f"{name} exceeds the supported nesting depth", name)
    if name.casefold() in SENSITIVE_NAMES or schema.get("format") == "password":
        return _fail(f"{name} is a credential field and must come from a secure fixture", name)
    documented = _documented_candidate(schema, name)
    if documented:
        return documented
    unsupported = sorted(UNSUPPORTED_SCHEMA_KEYWORDS.intersection(schema))
    if unsupported:
        return _fail(f"{name} uses unsupported constraints ({', '.join(unsupported)}); provide an example or fixture", name)

    if any(key in schema for key in _COMPOSITION):
        base = {k: v for k, v in schema.items() if k not in _COMPOSITION}
        if "allOf" in schema:
            base = merge_schemas(base, *[b for b in schema["allOf"] if isinstance(b, dict)])
        branches = schema.get("oneOf") or schema.get("anyOf") or [{}]
        reasons = []
        for branch in branches:
            if not isinstance(branch, dict):
                continue
            candidate = synthesize(merge_schemas(base, branch), name, depth=depth + 1)
            if candidate.ok and _valid(candidate.value, schema, name):
                return candidate
            reasons.append(candidate.reason or "branch value conflicts with another alternative")
        return _fail(f"{name}: no documented alternative could be generated ({'; '.join(reasons[:2])})", name)

    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        for value in enum:
            if value is not None and _valid(value, schema, name):
                return Synthesis(value=value, source="enum")
        return _fail(f"{name} has no valid enum value", name)

    kind = schema.get("type")
    if kind is None and "properties" in schema:
        kind = "object"
    value: Any
    if kind in {"integer", "number"}:
        value, problem = _numeric(schema, kind == "integer")
        if problem:
            return _fail(f"{name}: {problem}", name)
    elif kind == "boolean":
        value = True
    elif kind == "string":
        fmt = schema.get("format")
        if fmt in _FORMAT_VALUES:
            value = _FORMAT_VALUES[fmt]
        elif fmt is not None:
            return _fail(f"{name} uses format {fmt!r}, which cannot be generated safely", name)
        else:
            min_length = schema.get("minLength", 0) if isinstance(schema.get("minLength", 0), int) else 0
            max_length = schema.get("maxLength") if isinstance(schema.get("maxLength"), int) else None
            value = "sample"
            if len(value) < min_length:
                value = value + "a" * (min_length - len(value))
            if max_length is not None and len(value) > max_length:
                value = value[:max_length]
    elif kind == "array":
        items = schema.get("items")
        min_items = schema.get("minItems", 1) if isinstance(schema.get("minItems", 1), int) else 1
        max_items = schema.get("maxItems") if isinstance(schema.get("maxItems"), int) else None
        count = max(min_items, 1 if (max_items is None or max_items >= 1) else 0)
        if max_items is not None:
            count = min(count, max_items)
        if count == 0:
            value = []
        else:
            element = synthesize(items, f"{name}[]", depth=depth + 1)
            if not element.ok:
                return element
            if schema.get("uniqueItems") is True and count > 1:
                distinct = _distinct(element.value, count, items or {})
                if distinct is None:
                    return _fail(f"{name} needs {count} distinct items that cannot be generated reliably", name)
                value = distinct
            else:
                value = [element.value for _ in range(count)]
    elif kind == "object":
        properties = schema.get("properties") or {}
        value = {}
        for key in schema.get("required") or []:
            element = synthesize(properties.get(key), key, depth=depth + 1)
            if not element.ok:
                return element
            value[key] = element.value
        wanted = schema.get("minProperties") if isinstance(schema.get("minProperties"), int) else 0
        for key, prop in properties.items():
            if len(value) >= wanted:
                break
            if key not in value:
                element = synthesize(prop, key, depth=depth + 1)
                if element.ok:
                    value[key] = element.value
    elif kind is None and schema.get("nullable"):
        value = None
    else:
        return _fail(f"{name} has an unsupported type {kind!r}", name)

    if not _valid(value, schema, name):
        return _fail(f"{name} could not be generated within its documented constraints", name)
    return Synthesis(value=value)


@dataclass(frozen=True)
class Variant:
    label: str
    value: Any
    valid: bool
    constraint: str


def boundary_variants(schema: dict, name: str) -> list[Variant]:
    """Representative boundary values (valid limits and the first invalid value outside)."""
    variants: list[Variant] = []
    if not isinstance(schema, dict) or UNSUPPORTED_SCHEMA_KEYWORDS.intersection(schema) \
            or any(key in schema for key in _COMPOSITION):
        return variants
    kind = schema.get("type")
    if kind in {"integer", "number"}:
        for inclusive, exclusive, direction in (("minimum", "exclusiveMinimum", -1), ("maximum", "exclusiveMaximum", 1)):
            limit, is_exclusive = exclusive_bound(schema, inclusive, exclusive)
            if limit is None:
                continue
            if kind == "integer":
                edge = (math.floor(limit) + 1 if direction < 0 else math.ceil(limit) - 1) if is_exclusive else int(limit)
                outside = edge + direction
            else:
                edge = limit - direction if is_exclusive else limit
                outside = limit if is_exclusive else limit + direction
            variants.append(Variant(f"{name} at documented {inclusive}", edge, True, f"{name}.{inclusive}"))
            variants.append(Variant(f"{name} outside documented {inclusive}", outside, False, f"{name}.{inclusive}"))
    elif kind == "string" and not schema.get("format") and not schema.get("enum"):
        for bound, outside in (("minLength", -1), ("maxLength", 1)):
            limit = schema.get(bound)
            if isinstance(limit, int) and not isinstance(limit, bool):
                if limit <= 4096:
                    variants.append(Variant(f"{name} at documented {bound}", "a" * limit, True, f"{name}.{bound}"))
                if limit + outside >= 0 and limit + outside <= 4097 and not (bound == "minLength" and limit == 0):
                    variants.append(Variant(f"{name} outside documented {bound}", "a" * (limit + outside), False,
                                            f"{name}.{bound}"))
    elif kind == "array":
        element = synthesize(schema.get("items"), f"{name}[]")
        if element.ok:
            for bound, outside in (("minItems", -1), ("maxItems", 1)):
                limit = schema.get(bound)
                if isinstance(limit, int) and not isinstance(limit, bool) and limit <= 100:
                    items = (_distinct(element.value, limit, schema.get("items") or {}) if schema.get("uniqueItems") and limit > 1
                             else [element.value] * limit)
                    if items is not None:
                        variants.append(Variant(f"{name} with documented {bound}", items, True, f"{name}.{bound}"))
                    if limit + outside >= 0 and not (bound == "minItems" and limit == 0):
                        variants.append(Variant(f"{name} outside documented {bound}",
                                                [element.value] * (limit + outside), False, f"{name}.{bound}"))
    # Keep only variants whose validity matches the validator's verdict.
    return [variant for variant in variants if _valid(variant.value, schema, name) == variant.valid]


def wrong_type_value(schema: dict) -> Any | None:
    """A representative value of a clearly different JSON type, or ``None``."""
    kind = (schema or {}).get("type")
    return {"integer": "not-a-number", "number": "not-a-number", "boolean": "not-a-boolean",
            "string": 12345, "array": "not-an-array", "object": "not-an-object"}.get(kind)
