"""The Ledger: collections of records stored as JSON/CSV files in a git repository.

Layout inside the ledger root::

    collections/
      books.json            # data: a JSON array of records sorted by id (or books.csv)
      books.schema.json     # optional JSON Schema every record must satisfy

Every write (put, delete, create_collection, rollback) is one git commit, so history,
diff and rollback are plain git underneath.
"""

from __future__ import annotations

import csv
import io
import json
import re
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any

from .query import run_query
from .schema import validate

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
COLLECTIONS_DIR = "collections"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_REV_RE = re.compile(r"^[A-Za-z0-9._/@^~{}-]+$")
_FS = "\x1f"
_RS = "\x1e"


class LedgitError(Exception):
    """Base error for everything Ledgit raises on purpose."""


class NotFoundError(LedgitError):
    pass


class ValidationError(LedgitError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Ledger:
    def __init__(self, root: str | Path = ".", init: bool = True):
        self.root = Path(root).resolve()
        self.lock = threading.RLock()
        if init:
            self.root.mkdir(parents=True, exist_ok=True)
        if not self.root.is_dir():
            raise LedgitError(f"ledger root {self.root} does not exist")
        self._identity: list[str] | None = None
        inside = self._git("rev-parse", "--is-inside-work-tree", check=False).strip()
        if inside != "true":
            if not init:
                raise LedgitError(f"{self.root} is not a git repository")
            self._git("init", "-q", "-b", "main")
        (self.root / COLLECTIONS_DIR).mkdir(exist_ok=True)

    # ------------------------------------------------------------------ git plumbing
    def _ident_args(self) -> list[str]:
        if self._identity is None:
            args: list[str] = []
            if not self._run(["config", "user.name"], check=False).stdout.strip():
                args += ["-c", "user.name=Ledgit"]
            if not self._run(["config", "user.email"], check=False).stdout.strip():
                args += ["-c", "user.email=ledgit@localhost"]
            self._identity = args
        return self._identity

    def _run(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess[bytes]:
        proc = subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, check=False, stdin=subprocess.DEVNULL
        )
        if check and proc.returncode != 0:
            msg = proc.stderr.decode("utf-8", "replace").strip()
            raise LedgitError(f"git {' '.join(args[:2])} failed: {msg}")
        return proc

    def _git(self, *args: str, check: bool = True) -> str:
        return self._run([*self._ident_args(), *args], check).stdout.decode("utf-8", "replace")

    def _git_bytes(self, *args: str) -> bytes | None:
        proc = self._run(list(args), check=False)
        return proc.stdout if proc.returncode == 0 else None

    def _commit(self, paths: list[str], message: str) -> dict[str, Any]:
        self._ident_args()
        tracked = set(self._git("ls-files", "--", *paths).splitlines())
        paths = [x for x in paths if x in tracked or (self.root / x).exists()]
        if not paths:
            return {"commit": self.head(), "changed": False}
        self._git("add", "-A", "--", *paths)
        staged = self._run(["diff", "--cached", "--quiet", "--", *paths], check=False)
        if staged.returncode == 0:
            return {"commit": self.head(), "changed": False}
        self._git("commit", "-q", "-m", message, "--", *paths)
        return {"commit": self.head(), "changed": True}

    def head(self) -> str | None:
        out = self._run(["rev-parse", "--verify", "--quiet", "HEAD"], check=False)
        return out.stdout.decode().strip() or None

    def resolve(self, rev: str) -> str:
        if not rev or rev.startswith("-") or not _REV_RE.match(rev):
            raise LedgitError(f"invalid revision: {rev!r}")
        out = self._run(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], check=False)
        sha = out.stdout.decode().strip()
        if not sha:
            raise NotFoundError(f"unknown commit: {rev}")
        return sha

    # ------------------------------------------------------------------ collections
    @staticmethod
    def _check_name(name: str) -> str:
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise LedgitError(
                f"invalid collection name {name!r}: use lowercase letters, digits, '-' or '_'"
            )
        return name

    def _data_rel(self, name: str, fmt: str) -> str:
        return f"{COLLECTIONS_DIR}/{name}.{fmt}"

    def _schema_rel(self, name: str) -> str:
        return f"{COLLECTIONS_DIR}/{name}.schema.json"

    def _format(self, name: str) -> str | None:
        self._check_name(name)
        for fmt in ("json", "csv"):
            if (self.root / self._data_rel(name, fmt)).exists():
                return fmt
        return None

    def collections(self) -> list[str]:
        names: set[str] = set()
        for p in (self.root / COLLECTIONS_DIR).iterdir():
            if p.name.endswith(".schema.json"):
                names.add(p.name[: -len(".schema.json")])
            elif p.suffix in (".json", ".csv"):
                names.add(p.stem)
        return sorted(n for n in names if _NAME_RE.match(n))

    def schema(self, name: str, rev: str | None = None) -> dict[str, Any] | None:
        self._check_name(name)
        if rev is None:
            p = self.root / self._schema_rel(name)
            return json.loads(p.read_text("utf-8")) if p.exists() else None
        raw = self._git_bytes("show", f"{rev}:./{self._schema_rel(name)}")
        return json.loads(raw.decode("utf-8")) if raw else None

    def create_collection(
        self, name: str, schema: dict[str, Any] | None = None, fmt: str = "json"
    ) -> dict[str, Any]:
        self._check_name(name)
        if fmt not in ("json", "csv"):
            raise LedgitError("format must be 'json' or 'csv'")
        with self.lock:
            if self._format(name):
                raise LedgitError(f"collection {name!r} already exists")
            paths = [self._data_rel(name, fmt)]
            self._write_records(name, [], fmt, schema)
            if schema is not None:
                (self.root / self._schema_rel(name)).write_text(_dump(schema), "utf-8")
                paths.append(self._schema_rel(name))
            return self._commit(paths, f"create collection {name}")

    # ------------------------------------------------------------------ serialisation
    def _columns(self, records: list[dict[str, Any]], schema: dict[str, Any] | None) -> list[str]:
        cols: list[str] = ["id"]
        for key in (schema or {}).get("properties", {}):
            if key not in cols:
                cols.append(key)
        for r in records:
            for key in r:
                if key not in cols:
                    cols.append(key)
        return cols

    def _serialise(
        self, records: list[dict[str, Any]], fmt: str, schema: dict[str, Any] | None
    ) -> str:
        records = sorted(records, key=lambda r: str(r["id"]))
        if fmt == "json":
            return _dump(records)
        buf = io.StringIO()
        cols = self._columns(records, schema)
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(cols)
        for r in records:
            row = []
            for c in cols:
                v = r.get(c)
                if v is None:
                    row.append("")
                elif isinstance(v, bool):
                    row.append("true" if v else "false")
                elif isinstance(v, (list, dict)):
                    row.append(json.dumps(v, ensure_ascii=False))
                else:
                    row.append(str(v))
            w.writerow(row)
        return buf.getvalue()

    def _parse(self, text: str, fmt: str, schema: dict[str, Any] | None) -> list[dict[str, Any]]:
        if fmt == "json":
            data = json.loads(text) if text.strip() else []
            if not isinstance(data, list):
                raise LedgitError("a JSON collection file must contain an array of records")
            return data
        props = (schema or {}).get("properties", {})
        out: list[dict[str, Any]] = []
        for row in csv.DictReader(io.StringIO(text)):
            rec: dict[str, Any] = {}
            for key, raw in row.items():
                if raw is None or raw == "":
                    continue
                rec[key] = _coerce_cell(raw, props.get(key, {}).get("type"))
            out.append(rec)
        return out

    def _read_records(self, name: str) -> list[dict[str, Any]]:
        fmt = self._format(name)
        if fmt is None:
            raise NotFoundError(f"no such collection: {name}")
        text = (self.root / self._data_rel(name, fmt)).read_text("utf-8")
        return self._parse(text, fmt, self.schema(name))

    def _write_records(
        self,
        name: str,
        records: list[dict[str, Any]],
        fmt: str,
        schema: dict[str, Any] | None,
    ) -> None:
        path = self.root / self._data_rel(name, fmt)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self._serialise(records, fmt, schema), "utf-8")

    def _records_at(self, name: str, rev: str) -> list[dict[str, Any]] | None:
        """Records of a collection at a commit, or None if it did not exist there."""
        for fmt in ("json", "csv"):
            raw = self._git_bytes("show", f"{rev}:./{self._data_rel(name, fmt)}")
            if raw is not None:
                schema = self.schema(name, rev) or self.schema(name)
                return self._parse(raw.decode("utf-8"), fmt, schema)
        return None

    # ------------------------------------------------------------------ CRUD
    def put(
        self, collection: str, record: dict[str, Any], message: str | None = None
    ) -> dict[str, Any]:
        """Insert or replace a record (matched by id). Returns the stored record + commit."""
        if not isinstance(record, dict):
            raise ValidationError(["record must be a JSON object"])
        self._check_name(collection)
        with self.lock:
            fmt = self._format(collection)
            if fmt is None:
                raise NotFoundError(
                    f"no such collection: {collection} (create it first with create_collection)"
                )
            record = dict(record)
            created_id = "id" not in record or record["id"] in (None, "")
            if created_id:
                record["id"] = uuid.uuid4().hex[:8]
            schema = self.schema(collection)
            if schema:
                errors = validate(record, schema)
                if errors:
                    raise ValidationError(errors)
            records = self._read_records(collection)
            rid = str(record["id"])
            existing = next((r for r in records if str(r.get("id")) == rid), None)
            records = [r for r in records if str(r.get("id")) != rid] + [record]
            self._write_records(collection, records, fmt, schema)
            verb = "update" if existing else "insert"
            res = self._commit(
                [self._data_rel(collection, fmt)], message or f"{verb} {collection}/{rid}"
            )
            return {"record": record, "created": existing is None, **res}

    def get(self, collection: str, record_id: Any) -> dict[str, Any]:
        for r in self._read_records(collection):
            if str(r.get("id")) == str(record_id):
                return r
        raise NotFoundError(f"{collection}/{record_id} not found")

    def delete(self, collection: str, record_id: Any, message: str | None = None) -> dict[str, Any]:
        with self.lock:
            fmt = self._format(collection)
            if fmt is None:
                raise NotFoundError(f"no such collection: {collection}")
            records = self._read_records(collection)
            kept = [r for r in records if str(r.get("id")) != str(record_id)]
            if len(kept) == len(records):
                raise NotFoundError(f"{collection}/{record_id} not found")
            self._write_records(collection, kept, fmt, self.schema(collection))
            return self._commit(
                [self._data_rel(collection, fmt)], message or f"delete {collection}/{record_id}"
            )

    def query(
        self,
        collection: str,
        where: dict[str, Any] | None = None,
        sort: str | list[str] | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return run_query(self._read_records(collection), where, sort, limit, offset)

    def count(self, collection: str, where: dict[str, Any] | None = None) -> int:
        return len(self.query(collection, where))

    # ------------------------------------------------------------------ history
    def history(
        self, collection: str | None = None, record_id: Any = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Commits (newest first). With record_id: only commits that changed that record."""
        if self.head() is None:
            return []
        if record_id is not None:
            if not collection:
                raise LedgitError("record history needs a collection")
            return self._record_history(collection, str(record_id), limit)
        paths = [COLLECTIONS_DIR]
        if collection:
            self._check_name(collection)
            paths = [f"{COLLECTIONS_DIR}/{collection}.*"]
        out = self._git(
            "log", f"-n{int(limit)}", f"--format={_RS}%H{_FS}%an{_FS}%aI{_FS}%s", "--name-only",
            "--", *paths,
        )
        return _parse_log(out)

    def _record_history(self, collection: str, rid: str, limit: int) -> list[dict[str, Any]]:
        self._check_name(collection)
        out = self._git(
            "log", "--reverse", f"--format={_RS}%H{_FS}%an{_FS}%aI{_FS}%s", "--name-only",
            "--", f"{COLLECTIONS_DIR}/{collection}.*",
        )
        prev: dict[str, Any] | None = None
        entries: list[dict[str, Any]] = []
        for c in _parse_log(out):
            recs = self._records_at(collection, c["commit"]) or []
            cur = next((r for r in recs if str(r.get("id")) == rid), None)
            if cur != prev:
                action = "created" if prev is None else "deleted" if cur is None else "updated"
                entries.append({**c, "action": action, "record": cur, "previous": prev})
            prev = cur
        entries.reverse()
        return entries[: int(limit)]

    def diff(
        self, rev: str, to_rev: str | None = None, collection: str | None = None
    ) -> dict[str, Any]:
        """Record-level diff. One rev: that commit vs its parent. Two: rev -> to_rev."""
        b = self.resolve(to_rev or rev)
        if to_rev:
            a = self.resolve(rev)
        else:
            parent = self._run(["rev-parse", "--verify", "--quiet", f"{b}^"], check=False)
            a = parent.stdout.decode().strip()
            if not a:
                self._run(["hash-object", "-w", "-t", "tree", "--stdin"])  # make sure the empty tree exists
                a = EMPTY_TREE
        scope = f"{COLLECTIONS_DIR}/{collection}.*" if collection else COLLECTIONS_DIR
        if collection:
            self._check_name(collection)
        names_out = self._git("diff", "--name-only", a, b, "--", scope)
        names = sorted(
            {
                Path(line).name.split(".")[0]
                for line in names_out.splitlines()
                if line.strip()
            }
        )
        result: dict[str, Any] = {"from": a, "to": b, "collections": {}}
        for name in names:
            before = {} if a == EMPTY_TREE else _by_id(self._records_at(name, a) or [])
            after = _by_id(self._records_at(name, b) or [])
            entry = {
                "added": [after[k] for k in after if k not in before],
                "removed": [before[k] for k in before if k not in after],
                "changed": [
                    {"id": k, "before": before[k], "after": after[k], "fields": _fields(before[k], after[k])}
                    for k in after
                    if k in before and before[k] != after[k]
                ],
            }
            if any(entry.values()):
                result["collections"][name] = entry
        result["patch"] = self._git("diff", a, b, "--", scope)
        return result

    # ------------------------------------------------------------------ rollback
    def rollback(
        self, commit: str, collection: str | None = None, record_id: Any = None
    ) -> dict[str, Any]:
        """Restore state as of `commit`, recorded as a NEW commit (history is never rewritten).

        * no collection: every collection goes back to how it was at `commit`
        * collection: just that collection (data file and schema)
        * collection + record_id: just that one record (deleted if it did not exist then)
        """
        with self.lock:
            sha = self.resolve(commit)
            short = sha[:7]
            if record_id is not None:
                if not collection:
                    raise LedgitError("rolling back a record needs a collection")
                return self._rollback_record(collection, str(record_id), sha)
            if collection:
                self._check_name(collection)
                rels = [f"{COLLECTIONS_DIR}/{collection}.json", f"{COLLECTIONS_DIR}/{collection}.csv",
                        self._schema_rel(collection)]
                msg = f"rollback {collection} to {short}"
            else:
                tracked = self._git("ls-tree", "-r", "--name-only", sha, "--", COLLECTIONS_DIR)
                rels = [p for p in tracked.splitlines() if p]
                for p in (self.root / COLLECTIONS_DIR).iterdir():
                    rel = f"{COLLECTIONS_DIR}/{p.name}"
                    if p.is_file() and rel not in rels:
                        rels.append(rel)
                msg = f"rollback all collections to {short}"
            for rel in rels:
                raw = self._git_bytes("show", f"{sha}:./{rel}")
                target = self.root / rel
                if raw is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
            res = self._commit(rels, msg)
            return {**res, "restored_to": sha}

    def _rollback_record(self, collection: str, rid: str, sha: str) -> dict[str, Any]:
        fmt = self._format(collection)
        if fmt is None:
            raise NotFoundError(f"no such collection: {collection}")
        then = self._records_at(collection, sha)
        if then is None:
            raise NotFoundError(f"{collection} did not exist at {sha[:7]}")
        old = next((r for r in then if str(r.get("id")) == rid), None)
        records = [r for r in self._read_records(collection) if str(r.get("id")) != rid]
        if old is not None:
            records.append(old)
        self._write_records(collection, records, fmt, self.schema(collection))
        res = self._commit(
            [self._data_rel(collection, fmt)], f"rollback {collection}/{rid} to {sha[:7]}"
        )
        return {**res, "restored_to": sha, "record": old}


    def import_dir(self, src: str | Path, message: str | None = None) -> dict[str, Any]:
        """Copy *.json / *.csv collection files from a directory in, as one commit."""
        src = Path(src)
        if not src.is_dir():
            raise LedgitError(f"{src} is not a directory")
        rels = []
        with self.lock:
            for f in sorted(src.iterdir()):
                if f.is_file() and f.suffix in (".json", ".csv"):
                    stem = f.name.removesuffix(".schema.json") if f.name.endswith(".schema.json") else f.stem
                    self._check_name(stem)
                    (self.root / COLLECTIONS_DIR / f.name).write_bytes(f.read_bytes())
                    rels.append(f"{COLLECTIONS_DIR}/{f.name}")
            if not rels:
                raise LedgitError(f"no collection files found in {src}")
            return self._commit(rels, message or "import collections")


# ---------------------------------------------------------------------- helpers
def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def _coerce_cell(raw: str, typ: str | list[str] | None) -> Any:
    if isinstance(typ, list):
        typ = next((t for t in typ if t != "null"), None)
    try:
        if typ == "integer":
            return int(float(raw))
        if typ == "number":
            f = float(raw)
            return int(f) if f.is_integer() and "." not in raw else f
        if typ == "boolean":
            return raw.strip().lower() in ("true", "1", "yes")
        if typ in ("array", "object"):
            return json.loads(raw)
    except ValueError:
        return raw
    return raw


def _parse_log(out: str) -> list[dict[str, Any]]:
    commits = []
    for chunk in out.split(_RS):
        if not chunk.strip():
            continue
        head, _, files = chunk.partition("\n")
        sha, author, date, subject = head.split(_FS)
        commits.append(
            {
                "commit": sha,
                "short": sha[:7],
                "author": author,
                "date": date,
                "message": subject,
                "files": [f for f in files.splitlines() if f.strip()],
            }
        )
    return commits


def _by_id(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(r.get("id")): r for r in records}


def _fields(before: dict[str, Any], after: dict[str, Any]) -> dict[str, list[Any]]:
    return {
        k: [before.get(k), after.get(k)]
        for k in sorted(set(before) | set(after))
        if before.get(k) != after.get(k)
    }
