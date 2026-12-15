import json
import subprocess

import pytest

from ledgit import Ledger, NotFoundError, ValidationError
from ledgit.store import LedgitError

DUNE = "dune"


def git(led, *args):
    return subprocess.run(["git", *args], cwd=led.root, capture_output=True, text=True, check=True).stdout


def test_seeded_collection_and_query(ledger):
    assert ledger.collections() == ["books"]
    scifi = ledger.query("books", {"genres": {"$contains": "sci-fi"}}, sort="-year")
    assert [b["id"] for b in scifi][:2] == ["project-hail-mary", "neuromancer"]
    assert ledger.get("books", DUNE)["author"] == "Frank Herbert"
    with pytest.raises(NotFoundError):
        ledger.get("books", "nope")


def test_put_is_a_commit_and_validates(ledger):
    before = len(git(ledger, "log", "--oneline").splitlines())
    res = ledger.put("books", {"id": "emma", "title": "Emma", "author": "Jane Austen", "year": 1815})
    assert res["created"] and res["changed"]
    assert len(git(ledger, "log", "--oneline").splitlines()) == before + 1
    assert git(ledger, "log", "-1", "--format=%s").strip() == "insert books/emma"
    assert git(ledger, "status", "--porcelain").strip() == ""

    with pytest.raises(ValidationError) as exc:
        ledger.put("books", {"id": "x", "title": "No author"})
    assert any("author" in e for e in exc.value.errors)
    with pytest.raises(ValidationError):
        ledger.put("books", {"id": "x", "title": "T", "author": "A", "year": "1999"})
    # rejected writes leave no commit behind
    assert len(git(ledger, "log", "--oneline").splitlines()) == before + 1


def test_put_replaces_and_generates_ids(empty):
    empty.create_collection("notes")
    r = empty.put("notes", {"text": "hello"})
    rid = r["record"]["id"]
    assert len(rid) == 8
    r2 = empty.put("notes", {"id": rid, "text": "changed"})
    assert not r2["created"]
    assert empty.query("notes") == [{"id": rid, "text": "changed"}]


def test_noop_write_makes_no_commit(ledger):
    rec = ledger.get("books", DUNE)
    res = ledger.put("books", rec)
    assert res["changed"] is False


def test_delete(ledger):
    ledger.delete("books", DUNE)
    with pytest.raises(NotFoundError):
        ledger.get("books", DUNE)
    with pytest.raises(NotFoundError):
        ledger.delete("books", DUNE)


def test_bad_collection_names(ledger):
    for name in ("../etc/passwd", "Books", "", "a/b", ".hidden"):
        with pytest.raises(LedgitError):
            ledger.get(name, "x")


def test_csv_collection_roundtrip(empty):
    schema = {
        "type": "object",
        "required": ["id", "name"],
        "properties": {
            "id": {"type": "string"},
            "name": {"type": "string"},
            "qty": {"type": "integer"},
            "price": {"type": "number"},
            "organic": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
    }
    empty.create_collection("pantry", schema, fmt="csv")
    empty.put("pantry", {"id": "rice", "name": "Rice, basmati", "qty": 3, "price": 2.5, "organic": True, "tags": ["dry", "grain"]})
    empty.put("pantry", {"id": "salt", "name": "Salt", "qty": 1})
    text = (empty.root / "collections" / "pantry.csv").read_text()
    assert text.splitlines()[0] == "id,name,qty,price,organic,tags"
    assert '"Rice, basmati"' in text
    rice = empty.get("pantry", "rice")
    assert rice == {"id": "rice", "name": "Rice, basmati", "qty": 3, "price": 2.5, "organic": True, "tags": ["dry", "grain"]}
    assert [r["id"] for r in empty.query("pantry", {"qty": {"$gt": 2}})] == ["rice"]
    with pytest.raises(ValidationError):
        empty.put("pantry", {"id": "bad", "name": "Bad", "qty": "many"})
    # history works on csv too
    assert [h["action"] for h in empty.history("pantry", "rice")] == ["created"]


def test_collection_history_and_record_history(ledger):
    ledger.put("books", {**ledger.get("books", DUNE), "rating": 3.0})
    ledger.put("books", {"id": "other", "title": "Other", "author": "Someone"})
    ledger.put("books", {**ledger.get("books", DUNE), "rating": 5.0})
    ledger.delete("books", DUNE)

    whole = ledger.history()
    assert whole[0]["message"] == "delete books/dune"
    assert whole[-1]["message"].startswith("import collections")
    assert ledger.history(limit=2) == whole[:2]

    rec = ledger.history("books", DUNE)
    assert [h["action"] for h in rec] == ["deleted", "updated", "updated", "created"]
    assert rec[1]["record"]["rating"] == 5.0 and rec[1]["previous"]["rating"] == 3.0
    # the unrelated 'other' commit is not part of dune's history
    assert all("other" not in h["message"] for h in rec)


def test_diff(ledger):
    ledger.put("books", {**ledger.get("books", DUNE), "rating": 1.5})
    ledger.put("books", {"id": "new", "title": "New", "author": "N"})
    ledger.delete("books", "piranesi")
    h = ledger.history()
    d_update = ledger.diff(h[2]["commit"])
    assert d_update["collections"]["books"]["changed"][0]["fields"] == {"rating": [4.5, 1.5]}
    d_all = ledger.diff(h[3]["commit"], h[0]["commit"])
    books = d_all["collections"]["books"]
    assert [r["id"] for r in books["added"]] == ["new"]
    assert [r["id"] for r in books["removed"]] == ["piranesi"]
    assert "rating" in d_all["patch"]
    # the root commit diffs against the empty tree
    root = ledger.diff(h[-1]["commit"])
    assert len(root["collections"]["books"]["added"]) == 8
    with pytest.raises(NotFoundError):
        ledger.diff("deadbeef")
    with pytest.raises(LedgitError):
        ledger.diff("--output=/tmp/x")


def test_rollback_record(ledger):
    ledger.put("books", {**ledger.get("books", DUNE), "rating": 1.0})
    ledger.put("books", {"id": "keep", "title": "Keep", "author": "K"})
    first = ledger.history("books", DUNE)[-1]["commit"]
    res = ledger.rollback(first, "books", DUNE)
    assert res["changed"]
    assert ledger.get("books", DUNE)["rating"] == 4.5
    assert ledger.get("books", "keep")["title"] == "Keep"  # other records untouched
    # a record that did not exist yet is removed
    ledger.rollback(first, "books", "keep")
    with pytest.raises(NotFoundError):
        ledger.get("books", "keep")


def test_rollback_collection_and_all(ledger):
    base = ledger.head()
    ledger.put("books", {"id": "a", "title": "A", "author": "A"})
    ledger.delete("books", DUNE)
    ledger.create_collection("extra")
    ledger.put("extra", {"id": "1", "v": 1})
    n_commits = len(ledger.history(limit=100))

    ledger.rollback(base, "books")
    assert ledger.get("books", DUNE)
    with pytest.raises(NotFoundError):
        ledger.get("books", "a")
    assert ledger.get("extra", "1")  # other collection untouched

    ledger.rollback(base)  # everything, so 'extra' disappears
    assert ledger.collections() == ["books"]
    assert len(ledger.history(limit=100)) == n_commits + 2  # rollbacks are new commits
    assert git(ledger, "status", "--porcelain").strip() == ""


def test_rollback_rejects_bad_revs(ledger):
    for bad in ("nope", "--hard", "-x", "a b"):
        with pytest.raises(LedgitError):
            ledger.rollback(bad)


def test_works_inside_existing_repo_with_identity(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Ada"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "ada@example.com"], check=True)
    led = Ledger(tmp_path)
    led.create_collection("t")
    led.put("t", {"id": "1"})
    assert led.history()[0]["author"] == "Ada"


def test_json_file_is_stable_and_sorted(ledger):
    ledger.put("books", {"id": "aaa", "title": "First", "author": "X"})
    data = json.loads((ledger.root / "collections" / "books.json").read_text())
    assert [r["id"] for r in data] == sorted(r["id"] for r in data)


def test_reopen_requires_repo(tmp_path):
    with pytest.raises(LedgitError):
        Ledger(tmp_path / "missing", init=False)
