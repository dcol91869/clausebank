"""Typed template variables: schema validation and input coercion.

A template declares the variables it needs. The schema drives the input form,
is validated when the template is submitted for review, and is enforced on
every generation, so a document is never produced with a missing party name
or a malformed date.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from .errors import InvalidInput

TYPES = {"text", "number", "money", "date", "bool", "choice", "party_list"}
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass
class Variable:
    name: str
    type: str
    label: str = ""
    required: bool = True
    default: Any = None
    choices: list[str] = field(default_factory=list)
    help: str = ""

    @classmethod
    def parse(cls, raw: dict) -> Variable:
        v = cls(**{k: raw[k] for k in raw if k in cls.__dataclass_fields__})
        if not NAME_RE.match(v.name):
            raise InvalidInput(f"variable name {v.name!r} must be lower_snake_case")
        if v.type not in TYPES:
            raise InvalidInput(f"variable {v.name!r} has unknown type {v.type!r}", allowed=sorted(TYPES))
        if v.type == "choice" and not v.choices:
            raise InvalidInput(f"choice variable {v.name!r} needs choices")
        v.label = v.label or v.name.replace("_", " ").capitalize()
        return v


def parse_schema(raw: list[dict]) -> list[Variable]:
    variables = [Variable.parse(r) for r in raw]
    names = [v.name for v in variables]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise InvalidInput(f"duplicate variables: {sorted(dupes)}")
    return variables


def coerce(variables: list[Variable], inputs: dict[str, Any]) -> dict[str, Any]:
    """Validate and convert raw inputs (e.g. JSON) into typed values for rendering.

    >>> v = parse_schema([{"name": "fee", "type": "money"}, {"name": "start", "type": "date"},
    ...                   {"name": "mutual", "type": "bool", "required": False, "default": False}])
    >>> coerce(v, {"fee": "1,250.50", "start": "2026-12-06"})
    {'fee': Decimal('1250.50'), 'start': datetime.date(2026, 12, 6), 'mutual': False}
    """
    errors: dict[str, str] = {}
    out: dict[str, Any] = {}
    unknown = set(inputs) - {v.name for v in variables}
    for name in sorted(unknown):
        errors[name] = "not a variable of this template"
    for v in variables:
        raw = inputs.get(v.name, v.default)
        if raw is None or raw == "" or raw == []:
            if v.required:
                errors[v.name] = "required"
            out[v.name] = None if v.type != "party_list" else []
            continue
        try:
            out[v.name] = _convert(v, raw)
        except (ValueError, InvalidOperation, TypeError) as exc:
            errors[v.name] = str(exc) or f"invalid {v.type}"
    if errors:
        raise InvalidInput("inputs failed validation", errors=errors)
    return out


def _convert(v: Variable, raw: Any) -> Any:
    if v.type == "text":
        return str(raw).strip()
    if v.type == "number":
        return Decimal(str(raw))
    if v.type == "money":
        value = Decimal(str(raw).replace(",", "").replace("$", "").strip())
        if value < 0:
            raise ValueError("must not be negative")
        return value
    if v.type == "date":
        if isinstance(raw, date):
            return raw
        try:
            return date.fromisoformat(str(raw))
        except ValueError:
            raise ValueError("use the format YYYY-MM-DD") from None
    if v.type == "bool":
        if isinstance(raw, bool):
            return raw
        if str(raw).lower() in {"true", "yes", "1"}:
            return True
        if str(raw).lower() in {"false", "no", "0"}:
            return False
        raise ValueError("must be true or false")
    if v.type == "choice":
        if raw not in v.choices:
            raise ValueError(f"must be one of {v.choices}")
        return raw
    if v.type == "party_list":
        if not isinstance(raw, list) or not all(isinstance(p, dict) and p.get("name") for p in raw):
            raise ValueError("must be a list of parties, each with a name")
        return [{"name": p["name"].strip(), "abn": p.get("abn"), "address": p.get("address", "")} for p in raw]
    raise ValueError(f"unsupported type {v.type}")


def jsonable(values: dict[str, Any]) -> dict[str, Any]:
    """Stable JSON form of typed inputs, stored with each generation for reproduction."""
    return {k: (str(v) if isinstance(v, (Decimal, date)) else v) for k, v in values.items()}
