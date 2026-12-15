import json
import threading
import urllib.error
import urllib.request

import pytest

from ledgit.server import make_server


def start(ledger, token=None):
    httpd = make_server(ledger, "127.0.0.1", 0, token)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


@pytest.fixture
def api(ledger):
    httpd, base = start(ledger)
    yield base
    httpd.shutdown()
    httpd.server_close()


def call(base, method, path, body=None, headers=None, ctype="application/json"):
    data = None if body is None else json.dumps(body).encode()
    h = dict(headers or {})
    if data is not None:
        h["Content-Type"] = ctype
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            raw, status, ct = r.read(), r.status, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raw, status, ct = e.read(), e.code, e.headers.get("Content-Type", "")
    return status, (json.loads(raw) if "json" in ct and "manifest" not in ct else raw)


def test_collections_and_query(api):
    s, cols = call(api, "GET", "/api/collections")
    assert s == 200 and cols[0]["name"] == "books" and cols[0]["count"] == 8
    assert cols[0]["schema"]["required"] == ["id", "title", "author"]
    s, d = call(api, "GET", "/api/collections/books/records?f=year%3C1970&sort=-year&limit=2")
    assert s == 200 and d["total"] == 4 and [r["id"] for r in d["records"]] == ["left-hand-of-darkness", "dune"]
    s, d = call(api, "GET", "/api/collections/books/records?q=hobbit")
    assert d["total"] == 1
    where = json.dumps({"rating": {"$gte": 4.7}}).replace(" ", "")
    s, d = call(api, "GET", "/api/collections/books/records?where=" + where)
    assert {r["id"] for r in d["records"]} == {"the-hobbit", "project-hail-mary"}


def test_crud_over_http(api):
    rec = {"id": "emma", "title": "Emma", "author": "Jane Austen", "year": 1815}
    s, res = call(api, "POST", "/api/collections/books/records", rec)
    assert s == 200 and res["created"] and len(res["commit"]) == 40
    s, got = call(api, "GET", "/api/collections/books/records/emma")
    assert got == rec
    s, res = call(api, "PUT", "/api/collections/books/records/emma", {**rec, "year": 1816})
    assert s == 200 and not res["created"]
    s, res = call(api, "PUT", "/api/collections/books/records/emma", {**rec, "id": "other"})
    assert s == 400
    s, res = call(api, "POST", "/api/collections/books/records", {"id": "bad", "title": "x"})
    assert s == 422 and any("author" in e for e in res["errors"])
    s, _ = call(api, "DELETE", "/api/collections/books/records/emma")
    assert s == 200
    s, _ = call(api, "GET", "/api/collections/books/records/emma")
    assert s == 404


def test_history_diff_rollback_over_http(api):
    call(api, "PUT", "/api/collections/books/records/dune",
         {"id": "dune", "title": "Dune", "author": "Frank Herbert", "year": 1965, "rating": 1})
    s, hist = call(api, "GET", "/api/history?collection=books&id=dune")
    assert [h["action"] for h in hist] == ["updated", "created"]
    s, d = call(api, "GET", "/api/diff?rev=" + hist[0]["commit"] + "&collection=books")
    assert d["collections"]["books"]["changed"][0]["id"] == "dune"
    s, res = call(api, "POST", "/api/rollback", {"commit": hist[1]["commit"], "collection": "books", "id": "dune"})
    assert s == 200 and res["record"]["rating"] == 4.5
    s, got = call(api, "GET", "/api/collections/books/records/dune")
    assert got["rating"] == 4.5
    s, res = call(api, "POST", "/api/rollback", {"commit": "nope"})
    assert s == 404


def test_create_collection_via_api(api):
    s, _ = call(api, "POST", "/api/collections", {"name": "todo", "schema": {"type": "object"}})
    assert s == 200
    s, _ = call(api, "POST", "/api/collections", {"name": "../x"})
    assert s == 400


def test_security_checks(api):
    s, _ = call(api, "POST", "/api/collections/books/records", {"id": "x"}, ctype="text/plain")
    assert s == 415
    s, _ = call(api, "GET", "/api/collections", headers={"Origin": "http://evil.example"})
    assert s == 403
    host = api.removeprefix("http://")
    s, _ = call(api, "GET", "/api/collections", headers={"Origin": "http://" + host})
    assert s == 200
    s, _ = call(api, "GET", "/../../etc/passwd")
    assert s == 404
    s, _ = call(api, "GET", "/%2e%2e/%2e%2e/etc/passwd")
    assert s == 404


def test_token_protection(ledger):
    httpd, base = start(ledger, token="s3cret")
    try:
        assert call(base, "GET", "/api/collections")[0] == 401
        assert call(base, "GET", "/api/collections", headers={"Authorization": "Bearer wrong"})[0] == 401
        assert call(base, "GET", "/api/collections", headers={"Authorization": "Bearer s3cret"})[0] == 200
        assert call(base, "GET", "/api/collections?token=s3cret")[0] == 200
        assert call(base, "GET", "/")[0] == 200  # the app shell itself is public
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_serves_pwa_files(api):
    for path, needle in [("/", b"<table"), ("/app.js", b"Ledgit PWA"), ("/sw.js", b"caches"),
                         ("/styles.css", b"max-width: 640px"), ("/icons/icon-192.png", b"\x89PNG")]:
        s, body = call(api, "GET", path)
        assert s == 200 and needle in body, path
    req = urllib.request.urlopen(api + "/manifest.webmanifest")
    assert req.headers["Content-Type"] == "application/manifest+json"
