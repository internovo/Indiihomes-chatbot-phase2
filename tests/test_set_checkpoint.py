"""scripts/set_checkpoint.py: validated, UTC-normalised, written through
utils/checkpoint (atomic), never to the real state/ directory."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import set_checkpoint  # noqa: E402

from utils import checkpoint  # noqa: E402


@pytest.fixture(autouse=True)
def temp_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "checkpoint.json"
    monkeypatch.setattr(checkpoint, "_CHECKPOINT_PATH", str(path))
    yield path


def test_ist_time_is_stored_as_utc_in_the_worker_format(temp_checkpoint):
    assert set_checkpoint.main(["--at", "2026-12-15T10:30:00+05:30"]) == 0
    assert json.loads(temp_checkpoint.read_text(encoding="utf-8")) == {"last_processed": "2026-12-15T05:00:00.000Z"}
    assert checkpoint.get_after_date() == "2026-12-15T05:00:00.000Z"


def test_z_suffix_and_now(temp_checkpoint):
    assert set_checkpoint.to_checkpoint("2026-12-15T05:00:00Z") == "2026-12-15T05:00:00.000Z"
    assert set_checkpoint.to_checkpoint("now").endswith(".000Z")


@pytest.mark.parametrize("bad", ["2026-12-15T10:30:00", "yesterday", ""])
def test_refuses_naive_or_unparseable_times_and_writes_nothing(temp_checkpoint, bad):
    checkpoint.save_checkpoint("2026-07-30T14:50:12.000Z")
    assert set_checkpoint.main(["--at", bad]) == 2
    assert checkpoint.peek() == "2026-07-30T14:50:12.000Z"


def test_no_tmp_file_left_behind(temp_checkpoint):
    set_checkpoint.main(["--at", "now"])
    assert sorted(p.name for p in temp_checkpoint.parent.iterdir()) == ["checkpoint.json"]
