import pytest

from ledgit.query import parse_where, run_query
from ledgit.schema import validate

SCHEMA = {
    "type": "object",
    "required": ["id", "title"],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "pattern": "^[a-z]+$"},
        "title": {"type": "string", "minLength": 2},
        "year": {"type": "integer", "minimum": 1000, "maximum": 2100},
        "tags": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
        "day": {"type": "string", "format": "date"},
        "kind": {"enum": ["a", "b"]},
    },
}


def test_valid_record():
    assert validate({"id": "abc", "title": "Hi", "year": 2000, "tags": ["x"], "day": "2024-02-29"}, SCHEMA) == []


@pytest.mark.parametrize(
    "bad,needle",
    [
        ({"id": "abc"}, "missing required property 'title'"),
        ({"id": "ABC", "title": "Hi"}, "pattern"),
        ({"id": "a", "title": "H"}, "minLength"),
        ({"id": "a", "title": "Hi", "year": "2000"}, "expected integer"),
        ({"id": "a", "title": "Hi", "year": True}, "expected integer"),
        ({"id": "a", "title": "Hi", "year": 999}, "minimum"),
        ({"id": "a", "title": "Hi", "tags": ["x", "x"]}, "unique"),
        ({"id": "a", "title": "Hi", "tags": [1]}, "expected string"),
        ({"id": "a", "title": "Hi", "day": "2024-13-01"}, "not a valid date"),
        ({"id": "a", "title": "Hi", "kind": "c"}, "one of"),
        ({"id": "a", "title": "Hi", "extra": 1}, "unexpected property"),
    ],
)
def test_invalid_records(bad, needle):
    errors = validate(bad, SCHEMA)
    assert errors and any(needle in e for e in errors), errors


RECS = [
    {"id": "1", "title": "Dune", "year": 1965, "tags": ["sf", "classic"]},
    {"id": "2", "title": "Emma", "year": 1815, "tags": ["classic"]},
    {"id": "3", "title": "Neuromancer", "year": 1984, "tags": ["sf"]},
    {"id": "4", "title": "Undated"},
]


def ids(rows):
    return [r["id"] for r in rows]


def test_filters():
    assert ids(run_query(RECS, {"year": {"$gte": 1900}})) == ["1", "3"]
    assert ids(run_query(RECS, {"tags": {"$contains": "sf"}})) == ["1", "3"]
    assert ids(run_query(RECS, {"title": {"$icontains": "EMMA"}})) == ["2"]
    assert ids(run_query(RECS, {"year": {"$exists": False}})) == ["4"]
    assert ids(run_query(RECS, {"id": {"$in": ["1", "4"]}})) == ["1", "4"]
    assert ids(run_query(RECS, {"title": "Dune"})) == ["1"]


def test_sort_limit_offset():
    assert ids(run_query(RECS, sort="year")) == ["2", "1", "3", "4"]  # missing values last
    assert ids(run_query(RECS, sort="-year")) == ["3", "1", "2", "4"]
    assert ids(run_query(RECS, sort="-year", limit=2, offset=1)) == ["1", "2"]


def test_parse_where():
    assert parse_where(["year>=1950", "year<2000", "title~dune", "read=true"]) == {
        "year": {"$gte": 1950, "$lt": 2000},
        "title": {"$icontains": "dune"},
        "read": {"$eq": True},
    }
    with pytest.raises(ValueError):
        parse_where(["nonsense"])
