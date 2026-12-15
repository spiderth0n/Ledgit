"""The ledgit command line: put / get / query / history / diff / rollback and friends."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

from . import __version__
from .query import _coerce, parse_where
from .store import Ledger, LedgitError, ValidationError


def _out(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no records)"
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    cells = [[_cell(r.get(c)) for c in cols] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(cols)]
    line = "  ".join(c.ljust(w) for c, w in zip(cols, widths, strict=True))
    sep = "  ".join("-" * w for w in widths)
    body = ["  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)) for row in cells]
    return "\n".join([line, sep, *body])


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, dict)):
        v = json.dumps(v, ensure_ascii=False)
    s = str(v)
    return s if len(s) <= 40 else s[:37] + "..."


def _record_from_args(args: argparse.Namespace) -> dict[str, Any]:
    rec: dict[str, Any] = {}
    if args.json:
        src = sys.stdin.read() if args.json == "-" else args.json
        if os.path.isfile(src):
            with open(src, encoding="utf-8") as fh:
                src = fh.read()
        rec = json.loads(src)
        if not isinstance(rec, dict):
            raise LedgitError("record must be a JSON object")
    for item in args.set or []:
        key, sep, raw = item.partition("=")
        if not sep:
            raise LedgitError(f"--set expects key=value, got {item!r}")
        try:
            rec[key] = json.loads(raw)
        except ValueError:
            rec[key] = _coerce(raw)
    if not rec:
        raise LedgitError("nothing to put: pass a JSON record and/or --set key=value")
    return rec


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ledgit", description="A git-backed versioned database.")
    p.add_argument("--version", action="version", version=f"ledgit {__version__}")
    p.add_argument(
        "-C", "--root", default=os.environ.get("LEDGIT_ROOT", "."),
        help="ledger directory (default: $LEDGIT_ROOT or the current directory)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create a ledger (git repo) here")
    s.add_argument("--seed", metavar="DIR", help="import collection files from DIR")

    sub.add_parser("collections", help="list collections")

    s = sub.add_parser("create", help="create a collection")
    s.add_argument("name")
    s.add_argument("--schema", metavar="FILE", help="JSON Schema file")
    s.add_argument("--format", choices=["json", "csv"], default="json")

    s = sub.add_parser("put", help="insert or replace a record (one git commit)")
    s.add_argument("collection")
    s.add_argument("json", nargs="?", help="record as JSON, a file path, or - for stdin")
    s.add_argument("-s", "--set", action="append", metavar="KEY=VALUE")
    s.add_argument("-m", "--message")

    s = sub.add_parser("get", help="print one record")
    s.add_argument("collection")
    s.add_argument("id")

    s = sub.add_parser("delete", help="delete a record (one git commit)")
    s.add_argument("collection")
    s.add_argument("id")
    s.add_argument("-m", "--message")

    s = sub.add_parser("query", help="filter and sort records")
    s.add_argument("collection")
    s.add_argument("-w", "--where", action="append", default=[], metavar="EXPR",
                   help="filter like 'year>=1950', 'author~orwell', 'read=true' (repeatable)")
    s.add_argument("--where-json", metavar="JSON", help="filter as a JSON object ($gt, $in, ...)")
    s.add_argument("--sort", help="e.g. '-year,title' (leading - is descending)")
    s.add_argument("--limit", type=int)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--table", action="store_true", help="pretty table instead of JSON")

    s = sub.add_parser("history", help="commit history, optionally for one collection/record")
    s.add_argument("collection", nargs="?")
    s.add_argument("id", nargs="?")
    s.add_argument("-n", "--limit", type=int, default=20)

    s = sub.add_parser("diff", help="record-level diff of a commit (or between two commits)")
    s.add_argument("rev")
    s.add_argument("to", nargs="?")
    s.add_argument("-c", "--collection")
    s.add_argument("--patch", action="store_true", help="print the raw git patch")

    s = sub.add_parser("rollback", help="restore an earlier state as a NEW commit")
    s.add_argument("commit")
    s.add_argument("-c", "--collection", help="only this collection")
    s.add_argument("--id", help="only this record (needs --collection)")

    s = sub.add_parser("serve", help="local HTTP API + PWA table editor")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--token", default=os.environ.get("LEDGIT_TOKEN"),
                   help="require this bearer token for /api (use it when binding 0.0.0.0)")

    sub.add_parser("mcp", help="run the MCP server over stdio")
    return p


def run(args: argparse.Namespace) -> int:
    if args.cmd == "mcp":
        from .mcp_server import serve_stdio

        return serve_stdio(args.root)
    if args.cmd == "init":
        # 'init' always makes this directory its own git repo (even inside another project's checkout)
        os.makedirs(args.root, exist_ok=True)
        if not os.path.exists(os.path.join(args.root, ".git")):
            subprocess.run(["git", "init", "-q", "-b", "main", args.root], check=True)
    ledger = Ledger(args.root)
    cmd = args.cmd
    if cmd == "init":
        res = ledger.import_dir(args.seed) if args.seed else {"root": str(ledger.root)}
        _out(res)
    elif cmd == "collections":
        _out([{"name": n, "records": ledger.count(n)} for n in ledger.collections()])
    elif cmd == "create":
        schema = None
        if args.schema:
            with open(args.schema, encoding="utf-8") as fh:
                schema = json.load(fh)
        _out(ledger.create_collection(args.name, schema, args.format))
    elif cmd == "put":
        _out(ledger.put(args.collection, _record_from_args(args), args.message))
    elif cmd == "get":
        _out(ledger.get(args.collection, args.id))
    elif cmd == "delete":
        _out(ledger.delete(args.collection, args.id, args.message))
    elif cmd == "query":
        where = parse_where(args.where)
        if args.where_json:
            where.update(json.loads(args.where_json))
        rows = ledger.query(args.collection, where, args.sort, args.limit, args.offset)
        print(_table(rows)) if args.table else _out(rows)
    elif cmd == "history":
        entries = ledger.history(args.collection, args.id, args.limit)
        if sys.stdout.isatty() or os.environ.get("LEDGIT_PRETTY"):
            for e in entries:
                print(f"{e['short']}  {e['date'][:19]}  {e['message']}")
        else:
            _out(entries)
    elif cmd == "diff":
        res = ledger.diff(args.rev, args.to, args.collection)
        if args.patch:
            print(res["patch"], end="")
        else:
            res.pop("patch")
            _out(res)
    elif cmd == "rollback":
        _out(ledger.rollback(args.commit, args.collection, args.id))
    elif cmd == "serve":
        from .server import serve

        serve(ledger, args.host, args.port, args.token)
    return 0


def _glue_dash_values(argv: list[str]) -> list[str]:
    """Let users write '--sort -year' (argparse would take -year for an option)."""
    out: list[str] = []
    for i, a in enumerate(argv):
        if out and out[-1] in ("--sort", "-w", "--where") and a.startswith("-") and len(a) > 1 and i:
            out[-1] = f"{out[-1]}={a}" if out[-1].startswith("--") else out[-1] + a
        else:
            out.append(a)
    return out


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(_glue_dash_values(sys.argv[1:] if argv is None else argv))
    try:
        return run(args)
    except ValidationError as exc:
        print("validation failed:", file=sys.stderr)
        for e in exc.errors:
            print(f"  - {e}", file=sys.stderr)
        return 2
    except (LedgitError, ValueError) as exc:
        print(f"ledgit: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
