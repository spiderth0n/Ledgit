"""Filtering and sorting for records.

Filters are Mongo-ish dicts: {"year": {"$gte": 1950}, "author": "Orwell"}.
Operators: $eq $ne $gt $gte $lt $lte $in $nin $contains $icontains $startswith $exists.
The CLI also accepts expressions such as "year>=1950" or "title~dune" (see parse_where).
"""

from __future__ import annotations

import re
from typing import Any

_EXPR = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*(>=|<=|!=|~|=|>|<)\s*(.*?)\s*$")
_OPS = {">=": "$gte", "<=": "$lte", "!=": "$ne", "~": "$icontains", "=": "$eq", ">": "$gt", "<": "$lt"}


def _coerce(text: str) -> Any:
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if low == "null":
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def parse_where(exprs: list[str]) -> dict[str, Any]:
    """Turn ["year>=1950", "author~orwell"] into a filter dict."""
    out: dict[str, Any] = {}
    for expr in exprs:
        m = _EXPR.match(expr)
        if not m:
            raise ValueError(f"bad filter expression: {expr!r} (use field<op>value)")
        field, op, raw = m.groups()
        cond = out.setdefault(field, {})
        if not isinstance(cond, dict):
            cond = out[field] = {"$eq": cond}
        cond[_OPS[op]] = _coerce(raw)
    return out


def _cmp(a: Any, b: Any) -> tuple[Any, Any] | None:
    if a is None or b is None:
        return None
    if isinstance(a, bool) or isinstance(b, bool):
        return (a, b) if type(a) is type(b) else None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a, b
    if isinstance(a, str) and isinstance(b, str):
        return a, b
    return None


def _get(record: dict[str, Any], dotted: str) -> Any:
    cur: Any = record
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


_MISSING = object()


def _match_op(op: str, value: Any, arg: Any) -> bool:
    if op == "$exists":
        return (value is not _MISSING) == bool(arg)
    if value is _MISSING:
        return op in ("$ne", "$nin")
    if op == "$eq":
        return value == arg
    if op == "$ne":
        return value != arg
    if op in ("$gt", "$gte", "$lt", "$lte"):
        pair = _cmp(value, arg)
        if pair is None:
            return False
        a, b = pair
        return {"$gt": a > b, "$gte": a >= b, "$lt": a < b, "$lte": a <= b}[op]
    if op == "$in":
        return value in arg
    if op == "$nin":
        return value not in arg
    if op in ("$contains", "$icontains"):
        if isinstance(value, list):
            if op == "$icontains":
                return str(arg).lower() in [str(v).lower() for v in value]
            return arg in value
        if isinstance(value, str):
            return (str(arg).lower() in value.lower()) if op == "$icontains" else str(arg) in value
        return False
    if op == "$startswith":
        return isinstance(value, str) and value.startswith(str(arg))
    raise ValueError(f"unknown operator {op}")


def matches(record: dict[str, Any], where: dict[str, Any] | None) -> bool:
    for field, cond in (where or {}).items():
        value = _get(record, field)
        if isinstance(cond, dict) and cond and all(k.startswith("$") for k in cond):
            if not all(_match_op(op, value, arg) for op, arg in cond.items()):
                return False
        elif value is _MISSING or value != cond:
            return False
    return True


def _sort_key(value: Any) -> tuple[int, Any]:
    if value is _MISSING or value is None:
        return (2, 0)
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, (int, float)):
        return (0, value)
    return (1, str(value).lower())


def run_query(
    records: list[dict[str, Any]],
    where: dict[str, Any] | None = None,
    sort: str | list[str] | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Filter, then sort (e.g. "-year,title"), then paginate."""
    rows = [r for r in records if matches(r, where)]
    keys = sort.split(",") if isinstance(sort, str) else list(sort or [])
    # stable multi-key sort: apply the least significant key first
    for key in reversed([k.strip() for k in keys if k.strip()]):
        desc = key.startswith("-")
        field = key.lstrip("+-")
        present = [r for r in rows if _get(r, field) not in (_MISSING, None)]
        absent = [r for r in rows if _get(r, field) in (_MISSING, None)]
        present.sort(key=lambda r, f=field: _sort_key(_get(r, f)), reverse=desc)
        rows = present + absent
    if offset:
        rows = rows[offset:]
    if limit is not None:
        rows = rows[:limit]
    return rows
