"""Ledgit as an MCP server: newline-delimited JSON-RPC 2.0 over stdio.

Tools: put_record, get_record, query, history, rollback.
Run with: python -m ledgit.mcp_server  (root from --root or $LEDGIT_ROOT, default cwd)
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, TextIO

from . import __version__
from .store import Ledger, LedgitError, ValidationError

PROTOCOL = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "put_record",
        "description": "Insert or replace a record in a collection (matched by id). The record "
        "is validated against the collection's JSON Schema and saved as one git commit.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collection": {"type": "string", "description": "Collection name, e.g. books."},
                "record": {"type": "object", "description": "The record. An id is generated if missing."},
                "message": {"type": "string", "description": "Optional commit message."},
            },
            "required": ["collection", "record"],
        },
    },
    {
        "name": "get_record",
        "description": "Fetch one record by id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collection": {"type": "string", "description": "Collection name."},
                "id": {"type": "string", "description": "Record id."},
            },
            "required": ["collection", "id"],
        },
    },
    {
        "name": "query",
        "description": "Filter and sort records. where is a JSON object such as "
        '{"year": {"$gte": 1950}, "author": {"$icontains": "orwell"}}.',
        "inputSchema": {
            "type": "object",
            "properties": {
                "collection": {"type": "string", "description": "Collection name."},
                "where": {"type": "object", "description": "Filter (supports $eq $ne $gt $gte $lt $lte $in $nin $contains $icontains $startswith $exists)."},
                "sort": {"type": "string", "description": "Comma separated fields, '-' prefix for descending, e.g. -year,title."},
                "limit": {"type": "integer", "description": "Max records to return."},
                "offset": {"type": "integer", "description": "Records to skip."},
            },
            "required": ["collection"],
        },
    },
    {
        "name": "history",
        "description": "List commits (newest first) for the whole ledger, a collection, or "
        "one record (with before/after snapshots). Use a commit sha with rollback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collection": {"type": "string", "description": "Limit to this collection."},
                "id": {"type": "string", "description": "Limit to this record (needs collection)."},
                "limit": {"type": "integer", "description": "Max commits (default 20)."},
            },
        },
    },
    {
        "name": "rollback",
        "description": "Restore an earlier state as a NEW commit (history is kept). With no "
        "collection everything is restored; with collection+id only that record.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "commit": {"type": "string", "description": "Commit sha (or ref) to restore."},
                "collection": {"type": "string", "description": "Only restore this collection."},
                "id": {"type": "string", "description": "Only restore this record."},
            },
            "required": ["commit"],
        },
    },
]


def call_tool(ledger: Ledger, name: str, args: dict[str, Any]) -> Any:
    if name == "put_record":
        return ledger.put(args["collection"], args["record"], args.get("message"))
    if name == "get_record":
        return ledger.get(args["collection"], args["id"])
    if name == "query":
        rows = ledger.query(
            args["collection"], args.get("where"), args.get("sort"),
            args.get("limit"), int(args.get("offset") or 0),
        )
        return {"count": len(rows), "records": rows}
    if name == "history":
        return ledger.history(args.get("collection"), args.get("id"), int(args.get("limit") or 20))
    if name == "rollback":
        return ledger.rollback(args["commit"], args.get("collection"), args.get("id"))
    raise LedgitError(f"unknown tool: {name}")


def handle(ledger: Ledger, msg: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC message; returns the response (None for notifications)."""
    method, mid = msg.get("method"), msg.get("id")

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if mid is None:  # notification (e.g. notifications/initialized)
        return None
    if method == "initialize":
        proto = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
        return ok({
            "protocolVersion": proto,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ledgit", "version": __version__},
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        if name not in {t["name"] for t in TOOLS}:
            return err(-32602, f"unknown tool: {name}")
        try:
            data = call_tool(ledger, name, params.get("arguments") or {})
            text, is_error = json.dumps(data, indent=2, ensure_ascii=False), False
        except ValidationError as exc:
            text, is_error = "validation failed: " + "; ".join(exc.errors), True
        except KeyError as exc:
            text, is_error = f"missing argument: {exc.args[0]}", True
        except (LedgitError, ValueError, TypeError) as exc:
            text, is_error = str(exc), True
        return ok({"content": [{"type": "text", "text": text}], "isError": is_error})
    return err(-32601, f"method not found: {method}")


def serve_stdio(root: str | None = None, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    ledger = Ledger(root or os.environ.get("LEDGIT_ROOT", "."))
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict):
                raise ValueError("not an object")
        except ValueError:
            resp: dict[str, Any] | None = {
                "jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"},
            }
        else:
            resp = handle(ledger, msg)
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


def main() -> None:
    root = None
    argv = sys.argv[1:]
    if argv[:1] in (["--root"], ["-C"]) and len(argv) > 1:
        root = argv[1]
    raise SystemExit(serve_stdio(root))


if __name__ == "__main__":
    main()
