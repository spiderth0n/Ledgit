import shutil
from pathlib import Path

import pytest

from ledgit import Ledger

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "books" / "collections"

if shutil.which("git") is None:  # pragma: no cover
    pytest.skip("git is required", allow_module_level=True)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.delenv(var, raising=False)
    led = Ledger(tmp_path / "ledger")
    led.import_dir(EXAMPLE)
    return led


@pytest.fixture
def empty(tmp_path):
    return Ledger(tmp_path / "empty")
