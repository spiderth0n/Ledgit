# Ledgit

**A database whose storage engine is git.** Collections are plain JSON or CSV files in a repository,
every record is checked against a JSON Schema, and **every write is a commit**, so you get history,
diff and rollback to any point in time for free, with data you can read, `grep`, review in a pull
request and push to GitHub.

- Python 3.11+ library and CLI (`ledgit put / get / query / history / diff / rollback`), **zero runtime dependencies**
- JSON Schema validation on every write (a built-in validator for the common keywords)
- Query with filters and sorting (`year>=1950`, `{"rating": {"$gte": 4}}`, `--sort -year`)
- Tiny local HTTP API (`ledgit serve`)
- Responsive, installable **PWA table editor** for desktop and phone
- **MCP server** with five tools (`put_record`, `get_record`, `query`, `history`, `rollback`), ready to be packaged by [Replin](https://github.com/spiderth0n/Replin)

## Quick start

```bash
git clone https://github.com/spiderth0n/Ledgit && cd Ledgit
make install                       # venv + editable install + pytest/ruff
make demo                          # put/get/query/history/rollback on a throwaway ledger
make run                           # PWA editor on http://localhost:8765 with the example books
```

Or by hand:

```bash
pip install git+https://github.com/spiderth0n/Ledgit
mkdir my-ledger && ledgit -C my-ledger init --seed examples/books/collections   # or: ledgit create notes
cd my-ledger

ledgit put books --set id=hyperion --set title=Hyperion --set author="Dan Simmons" --set year=1989
ledgit get books hyperion
ledgit query books --where "year<1970" --where "genres~classic" --sort -year --table
ledgit history books hyperion
ledgit diff HEAD                       # record-level diff of the last commit
ledgit rollback <commit> -c books --id hyperion
```

`-C DIR` (or `$LEDGIT_ROOT`) selects the ledger; the default is the current directory.

## Data model

```
my-ledger/                 <- a git repository
  collections/
    books.json             <- JSON array of records, sorted by id (diff friendly)
    books.schema.json      <- optional JSON Schema; every put is validated
    pantry.csv             <- CSV collections work too (types come from the schema)
```

- A record is a JSON object with an `id` (generated when missing). `put` inserts or replaces by id.
- CSV: first row is the header, nested values (arrays/objects) are stored as JSON in the cell, an
  empty cell means "absent", and numbers/booleans are typed from the schema.
- Collection names: lowercase letters, digits, `-` and `_`.
- Commit author is your git identity (falls back to `Ledgit <ledgit@localhost>` if none is set).

### Querying

CLI expressions: `field>=value`, `<=`, `>`, `<`, `=`, `!=` and `~` (case-insensitive contains).
JSON filters (API, MCP, `--where-json`): `$eq $ne $gt $gte $lt $lte $in $nin $contains $icontains $startswith $exists`,
dotted paths for nested fields. `--sort -year,title` sorts descending by year, then by title; records
missing the field sort last.

### History, diff, rollback

| Command | What it does |
| --- | --- |
| `ledgit history [collection] [id]` | commits (newest first); with an id, only commits that changed that record, with before/after |
| `ledgit diff REV [REV2] [-c collection] [--patch]` | record-level changes (added / removed / changed fields) or the raw git patch |
| `ledgit rollback COMMIT` | whole ledger back to how it was at COMMIT |
| `ledgit rollback COMMIT -c books` | one collection (data and schema) |
| `ledgit rollback COMMIT -c books --id dune` | one record (deleted if it did not exist back then) |

Rollback never rewrites history: it records a **new commit** that restores the old state, so a rollback can
itself be rolled back.

### Python library

```python
from ledgit import Ledger

db = Ledger("my-ledger")
db.put("books", {"id": "emma", "title": "Emma", "author": "Jane Austen", "year": 1815})
db.query("books", {"year": {"$lt": 1900}}, sort="-year", limit=10)
for entry in db.history("books", "emma"):
    print(entry["short"], entry["action"], entry["message"])
db.rollback(entry["commit"], "books", "emma")
```

Errors: `ValidationError` (with `.errors`), `NotFoundError`, `LedgitError`.

## Desktop and mobile usage

### PWA table editor

```bash
ledgit serve                       # http://localhost:8765, bound to 127.0.0.1
```

Pick a collection, search, sort by clicking a column, tap a row to edit it (the form is generated from the
JSON Schema), see validation errors inline, and open **History** to view diffs and roll back.

- **Desktop:** open the URL, then use your browser's *Install* button for a standalone window.
- **Phone, same machine over USB (Android):** `adb reverse tcp:8765 tcp:8765`, then open
  `http://localhost:8765` in Chrome. `localhost` counts as a secure context, so *Add to Home screen* and offline mode work.
- **Phone over Wi-Fi:** `ledgit serve --host 0.0.0.0 --token SECRET` and open `http://<your-ip>:8765`; the app
  asks for the token once. Browsers only enable installation and the offline service worker on **HTTPS or localhost**,
  so for a real install put it behind HTTPS (for example `tailscale serve`, Caddy, or a Cloudflare tunnel).
- **Offline:** the app shell and the last-loaded data are cached; offline the editor is read-only and shows an
  "offline" badge. Writes always go to the server (git needs the repo).
- Layout is mobile-first: below 640 px each row becomes a card and dialogs go full screen.

### HTTP API

| Method and path | Purpose |
| --- | --- |
| `GET /api/collections` / `POST` | list (with schema and count) / create `{name, schema?, format?}` |
| `GET /api/collections/<c>/records?f=year>=1950&sort=-year&limit=&offset=&q=text&where={json}` | query |
| `POST /api/collections/<c>/records` | put (upsert) |
| `GET` / `PUT` / `DELETE /api/collections/<c>/records/<id>` | one record |
| `GET /api/history?collection=&id=&limit=` | history |
| `GET /api/diff?rev=&to=&collection=` | record-level diff |
| `POST /api/rollback` `{commit, collection?, id?}` | rollback |

Errors are JSON `{"error": ...}` (422 with `errors[]` for schema violations). Writes need
`Content-Type: application/json`; cross-origin requests are rejected; `--token` adds bearer auth.
**Security:** there is no authentication unless you pass `--token`, so keep the default `127.0.0.1` binding
when you do not need other devices.

### MCP server

```bash
ledgit mcp                         # newline-delimited JSON-RPC over stdio, root from -C / $LEDGIT_ROOT
```

| Tool | Arguments |
| --- | --- |
| `put_record` | `collection`, `record`, `message?` |
| `get_record` | `collection`, `id` |
| `query` | `collection`, `where?`, `sort?`, `limit?`, `offset?` |
| `history` | `collection?`, `id?`, `limit?` |
| `rollback` | `commit`, `collection?`, `id?` |

## Architecture

```
  Claude Desktop / MCP clients     Browser / phone PWA        Scripts, CI
            | stdio JSON-RPC            | HTTP + JSON              | import / CLI
      mcp_server.py                server.py (+ web/)            cli.py
            \______________________________|__________________________/
                                         v
                               store.py  Ledger
        CRUD . validate (schema.py) . query (query.py) . history . diff . rollback
                                         |  git subprocess: add / commit / log / show / diff
                                         v
                       collections/*.json | *.csv  +  *.schema.json   (a plain git repo)
```

Every mutation takes the ledger's lock, writes the file, stages exactly the touched paths and makes one
commit; a no-op write makes no commit. History, diff and rollback read old file versions with `git show`.

## Package it with Replin

[Replin](https://github.com/spiderth0n/Replin) turns an MCP server into an installable plugin for Claude Desktop,
generic MCP clients, Android and iOS. This repo ships a manifest for it
(`replin/sample-manifest.json`, also at the root as `replin.manifest.json` so the repo itself is convertible):

```bash
pip install git+https://github.com/spiderth0n/Ledgit      # the server must be installed where the plugin runs
pip install git+https://github.com/spiderth0n/Replin

replin convert replin/sample-manifest.json --target claude_desktop --out dist   # claude_desktop_config.json entry
replin convert replin/sample-manifest.json --target generic_mcp    --out dist
replin convert replin/sample-manifest.json --target android_shell  --out dist
replin convert replin/sample-manifest.json --target ios_shell      --out dist

# bundle a Python payload (zip) for the mobile targets, from a clean checkout:
replin convert replin/sample-manifest.json --target android_shell --bundle python --project . --out dist

# or let Replin read the live server / clone the repo itself:
replin inspect "ledgit mcp"
replin convert spiderth0n/Ledgit --target generic_mcp --out dist
```

`make replin-demo` runs the four targets. Set `LEDGIT_ROOT` in the manifest's `env` to the ledger the
plugin should use. The Kotlin/Swift output is host-app starter code, as described in Replin's README; the
Android/iOS targets need a host app that embeds it.

## Development

```bash
make install && make test && make lint
```

50 tests cover the schema validator, queries, CRUD, CSV, history, diff, rollback, the HTTP API, the MCP
protocol (including a real stdio subprocess), the CLI and the PWA assets. CI runs them on Python 3.11 to 3.13.

## License and EULA

- **[LICENSE](LICENSE)**: MIT, covering the source code.
- **[EULA.md](EULA.md)**: terms for end users of packaged or hosted builds (for example a Replin plugin
  built from Ledgit). It adds to the MIT license and never restricts what MIT grants for the source.
