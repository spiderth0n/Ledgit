"""Tiny local HTTP API + static PWA host, standard library only.

GET    /api/info
GET    /api/collections                         POST (create: {name, schema?, format?})
GET    /api/collections/<c>                     schema + count
GET    /api/collections/<c>/records             ?f=year>=1950&sort=-year&limit=&offset=&q=text&where={json}
POST   /api/collections/<c>/records             put (upsert by id)
GET    /api/collections/<c>/records/<id>        PUT (replace)   DELETE
GET    /api/history                             ?collection=&id=&limit=
GET    /api/diff                                ?rev=&to=&collection=
POST   /api/rollback                            {commit, collection?, id?}
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from .query import parse_where
from .store import Ledger, LedgitError, NotFoundError, ValidationError

WEB_DIR = Path(__file__).parent / "web"
MAX_BODY = 1_000_000
_REC = re.compile(r"^/api/collections/([^/]+)/records(?:/([^/]+))?$")
_COL = re.compile(r"^/api/collections/([^/]+)$")


class ApiError(Exception):
    def __init__(self, status: int, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra or {}


def make_handler(ledger: Ledger, token: str | None = None) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"Ledgit/{__version__}"

        def log_message(self, fmt: str, *args: Any) -> None:  # keep stderr quiet
            pass

        # ---- plumbing
        def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, obj: Any) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

        def _body(self) -> Any:
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip()
            if ctype != "application/json":
                raise ApiError(415, "Content-Type must be application/json")
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ApiError(413, "request body too large")
            try:
                return json.loads(self.rfile.read(length) or b"null")
            except ValueError as exc:
                raise ApiError(400, f"invalid JSON: {exc}") from exc

        def _guard(self, query: dict[str, list[str]]) -> None:
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host"):
                raise ApiError(403, "cross-origin requests are not allowed")
            if token:
                auth = self.headers.get("Authorization", "")
                supplied = auth[7:] if auth.startswith("Bearer ") else (query.get("token") or [""])[0]
                if not hmac.compare_digest(supplied, token):
                    raise ApiError(401, "missing or wrong token")

        def _dispatch(self) -> None:
            url = urlparse(self.path)
            query = parse_qs(url.query)
            path = unquote(url.path)
            try:
                if path.startswith("/api/"):
                    self._guard(query)
                    self._json(200, self._api(path, query))
                elif self.command in ("GET", "HEAD"):
                    self._static(path)
                else:
                    raise ApiError(405, "method not allowed")
            except ApiError as exc:
                self._json(exc.status, {"error": exc.message, **exc.extra})
            except ValidationError as exc:
                self._json(422, {"error": "validation failed", "errors": exc.errors})
            except NotFoundError as exc:
                self._json(404, {"error": str(exc)})
            except (LedgitError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - last resort
                self._json(500, {"error": f"internal error: {exc}"})

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _dispatch

        # ---- static
        def _static(self, path: str) -> None:
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (WEB_DIR / rel).resolve()
            if WEB_DIR.resolve() not in target.parents or not target.is_file():
                raise ApiError(404, "not found")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix == ".webmanifest":
                ctype = "application/manifest+json"
            headers = {"Cache-Control": "no-cache"}
            if target.name == "sw.js":
                headers["Service-Worker-Allowed"] = "/"
            self._send(200, target.read_bytes(), ctype, headers)

        # ---- api
        def _api(self, path: str, q: dict[str, list[str]]) -> Any:
            m = self.command
            first = lambda k, d=None: (q.get(k) or [d])[0]  # noqa: E731
            if path == "/api/info" and m == "GET":
                return {"name": "ledgit", "version": __version__, "root": str(ledger.root),
                        "collections": ledger.collections()}
            if path == "/api/collections":
                if m == "GET":
                    return [_summary(ledger, n) for n in ledger.collections()]
                if m == "POST":
                    b = self._body() or {}
                    return ledger.create_collection(b.get("name", ""), b.get("schema"),
                                                    b.get("format", "json"))
            if (mt := _COL.match(path)) and m == "GET":
                return _summary(ledger, mt.group(1))
            if mt := _REC.match(path):
                col, rid = mt.group(1), mt.group(2)
                if rid is None and m == "GET":
                    where = parse_where(q.get("f", []))
                    if first("where"):
                        where.update(json.loads(first("where")))
                    rows = ledger.query(col, where, first("sort"))
                    text = (first("q") or "").lower()
                    if text:
                        rows = [r for r in rows if text in json.dumps(r, ensure_ascii=False).lower()]
                    total = len(rows)
                    off, lim = int(first("offset", "0")), first("limit")
                    rows = rows[off:] if lim is None else rows[off: off + int(lim)]
                    return {"records": rows, "total": total}
                if rid is None and m == "POST":
                    return ledger.put(col, self._body(), None)
                if rid is not None and m == "GET":
                    return ledger.get(col, rid)
                if rid is not None and m == "PUT":
                    rec = self._body()
                    if not isinstance(rec, dict):
                        raise ApiError(400, "record must be a JSON object")
                    if "id" in rec and str(rec["id"]) != rid:
                        raise ApiError(400, "id in body does not match the URL")
                    rec.setdefault("id", rid)
                    return ledger.put(col, rec, None)
                if rid is not None and m == "DELETE":
                    return ledger.delete(col, rid)
            if path == "/api/history" and m == "GET":
                return ledger.history(first("collection"), first("id"), int(first("limit", "50")))
            if path == "/api/diff" and m == "GET":
                if not first("rev"):
                    raise ApiError(400, "rev is required")
                return ledger.diff(first("rev"), first("to"), first("collection"))
            if path == "/api/rollback" and m == "POST":
                b = self._body() or {}
                return ledger.rollback(b.get("commit", ""), b.get("collection"), b.get("id"))
            raise ApiError(404, "no such endpoint")

    return Handler


def _summary(ledger: Ledger, name: str) -> dict[str, Any]:
    return {"name": name, "count": ledger.count(name), "schema": ledger.schema(name)}


def make_server(
    ledger: Ledger, host: str = "127.0.0.1", port: int = 8765, token: str | None = None
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(ledger, token))


def serve(ledger: Ledger, host: str = "127.0.0.1", port: int = 8765, token: str | None = None):
    httpd = make_server(ledger, host, port, token)
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host  # noqa: S104
    print(f"Ledgit {__version__} serving {ledger.root}")
    print(f"  editor: http://{shown}:{httpd.server_address[1]}/")
    if host not in ("127.0.0.1", "localhost", "::1") and not token:
        print("  WARNING: listening beyond localhost with no --token: anyone on the network can edit")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        httpd.server_close()
