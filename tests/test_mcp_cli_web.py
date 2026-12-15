import io
import json
import re
import subprocess
import sys
from pathlib import Path

from ledgit import mcp_server
from ledgit.cli import main

WEB = Path(mcp_server.__file__).parent / "web"
ROOT = Path(__file__).resolve().parent.parent


def rpc(ledger, method, params=None, mid=1):
    return mcp_server.handle(ledger, {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def tool(ledger, name, **args):
    res = rpc(ledger, "tools/call", {"name": name, "arguments": args})["result"]
    return res["isError"], res["content"][0]["text"]


def test_initialize_and_tools_list(ledger):
    init = rpc(ledger, "initialize", {"protocolVersion": "2024-11-05"})["result"]
    assert init["serverInfo"]["name"] == "ledgit" and "tools" in init["capabilities"]
    assert mcp_server.handle(ledger, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = rpc(ledger, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["put_record", "get_record", "query", "history", "rollback"]
    assert all(t["inputSchema"]["type"] == "object" for t in tools)
    assert rpc(ledger, "nope")["error"]["code"] == -32601


def test_mcp_tool_flow(ledger):
    err, text = tool(ledger, "put_record", collection="books", record={"id": "emma", "title": "Emma", "author": "Jane Austen"})
    assert not err and json.loads(text)["created"]
    err, text = tool(ledger, "get_record", collection="books", id="emma")
    assert json.loads(text)["title"] == "Emma"
    err, text = tool(ledger, "query", collection="books", where={"year": {"$lt": 1950}}, sort="year", limit=1)
    assert json.loads(text)["records"][0]["id"] == "the-hobbit"
    err, text = tool(ledger, "history", collection="books", id="emma")
    commit = json.loads(text)[0]["commit"]
    tool(ledger, "put_record", collection="books", record={"id": "emma", "title": "Emma!", "author": "Jane Austen"})
    err, text = tool(ledger, "rollback", commit=commit, collection="books", id="emma")
    assert not err and json.loads(text)["record"]["title"] == "Emma"


def test_mcp_errors_are_tool_errors(ledger):
    err, text = tool(ledger, "put_record", collection="books", record={"id": "x"})
    assert err and "validation failed" in text
    err, text = tool(ledger, "get_record", collection="books")
    assert err and "missing argument" in text
    err, text = tool(ledger, "get_record", collection="books", id="zzz")
    assert err and "not found" in text
    assert rpc(ledger, "tools/call", {"name": "bogus"})["error"]["code"] == -32602


def test_stdio_subprocess(ledger):
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_record", "arguments": {"collection": "books", "id": "dune"}}},
    ]
    stdin = "\n".join(json.dumps(m) for m in msgs) + "\nnot json\n"
    out = subprocess.run(
        [sys.executable, "-m", "ledgit.mcp_server", "--root", str(ledger.root)],
        input=stdin, capture_output=True, text=True, timeout=30, check=True,
    ).stdout.splitlines()
    replies = [json.loads(line) for line in out]
    assert [r.get("id") for r in replies] == [1, 2, 3, None]
    assert len(replies[1]["result"]["tools"]) == 5
    assert "Frank Herbert" in replies[2]["result"]["content"][0]["text"]
    assert replies[3]["error"]["code"] == -32700


def test_serve_stdio_function(ledger):
    stdin = io.StringIO('{"jsonrpc":"2.0","id":7,"method":"ping"}\n\n')
    stdout = io.StringIO()
    assert mcp_server.serve_stdio(str(ledger.root), stdin, stdout) == 0
    assert json.loads(stdout.getvalue()) == {"jsonrpc": "2.0", "id": 7, "result": {}}


# ---------------------------------------------------------------- CLI
def cli(capsys, root, *argv):
    code = main(["-C", str(root), *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_put_get_query_history_rollback(capsys, empty):
    root = empty.root
    schema = root / "schema.json"
    schema.write_text(json.dumps({"type": "object", "required": ["id", "n"], "properties": {"n": {"type": "integer"}}}))
    assert cli(capsys, root, "create", "nums", "--schema", str(schema))[0] == 0
    assert cli(capsys, root, "put", "nums", "--set", "id=a", "--set", "n=1")[0] == 0
    assert cli(capsys, root, "put", "nums", '{"id": "b", "n": 20}')[0] == 0
    code, _, err = cli(capsys, root, "put", "nums", "--set", "id=c", "--set", "n=abc")
    assert code == 2 and "expected integer" in err
    code, out, _ = cli(capsys, root, "query", "nums", "-w", "n>=1", "--sort", "-n")
    assert [r["id"] for r in json.loads(out)] == ["b", "a"]
    code, out, _ = cli(capsys, root, "query", "nums", "--table")
    assert out.splitlines()[0].split() == ["id", "n"]
    code, out, _ = cli(capsys, root, "get", "nums", "a")
    assert json.loads(out) == {"id": "a", "n": 1}
    code, out, _ = cli(capsys, root, "history", "nums", "a")
    commit = json.loads(out)[0]["commit"]
    cli(capsys, root, "put", "nums", "--set", "id=a", "--set", "n=2")
    code, out, _ = cli(capsys, root, "diff", "HEAD")
    assert json.loads(out)["collections"]["nums"]["changed"][0]["fields"] == {"n": [1, 2]}
    assert cli(capsys, root, "rollback", commit, "-c", "nums", "--id", "a")[0] == 0
    assert json.loads(cli(capsys, root, "get", "nums", "a")[1])["n"] == 1
    code, out, _ = cli(capsys, root, "collections")
    assert json.loads(out) == [{"name": "nums", "records": 2}]


def test_cli_errors(capsys, empty):
    assert cli(capsys, empty.root, "get", "nope", "x")[0] == 1
    assert cli(capsys, empty.root, "put", "nope")[0] == 1
    assert cli(capsys, empty.root, "rollback", "deadbeef")[0] == 1


# ---------------------------------------------------------------- PWA assets
def test_manifest_is_installable():
    m = json.loads((WEB / "manifest.webmanifest").read_text())
    assert m["display"] == "standalone" and m["start_url"] and m["name"] and m["short_name"]
    sizes = {i["sizes"] for i in m["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for icon in m["icons"]:
        assert (WEB / icon["src"]).is_file(), icon["src"]
    assert any(i.get("purpose") == "maskable" for i in m["icons"])


def test_index_is_mobile_first():
    html = (WEB / "index.html").read_text()
    assert 'name="viewport" content="width=device-width, initial-scale=1' in html
    assert 'rel="manifest"' in html and "app.js" in html and "styles.css" in html
    css = (WEB / "styles.css").read_text()
    assert "@media (max-width: 640px)" in css


def test_service_worker_precaches_existing_files():
    sw = (WEB / "sw.js").read_text()
    shell = re.search(r"const SHELL = \[(.*?)\];", sw, re.S).group(1)
    files = re.findall(r'"([^"]+)"', shell)
    assert len(files) >= 6
    for f in files:
        target = WEB / ("index.html" if f == "./" else f)
        assert target.is_file(), f


def test_app_js_never_uses_innerhtml():
    assert "innerHTML" not in (WEB / "app.js").read_text()


def test_replin_sample_manifest_matches_mcp_tools():
    m = json.loads((ROOT / "replin" / "sample-manifest.json").read_text())
    assert [t["name"] for t in m["tools"]] == [t["name"] for t in mcp_server.TOOLS]
    for t, live in zip(m["tools"], mcp_server.TOOLS, strict=True):
        assert {p["name"] for p in t["parameters"]} == set(live["inputSchema"]["properties"])
        assert {p["name"] for p in t["parameters"] if p["required"]} == set(live["inputSchema"].get("required", []))


def test_root_replin_manifest_is_a_copy_of_the_sample():
    assert (ROOT / "replin.manifest.json").read_text() == (ROOT / "replin" / "sample-manifest.json").read_text()
