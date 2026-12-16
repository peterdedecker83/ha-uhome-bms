"""Raw capture writer tests (no Home Assistant needed)."""

from __future__ import annotations

from datetime import UTC, datetime
import gzip
import importlib.util
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "uhome_capture_test", ROOT / "custom_components" / "uhome_bms" / "capture.py"
)
capture = importlib.util.module_from_spec(_spec)
sys.modules["uhome_capture_test"] = capture
_spec.loader.exec_module(capture)


def _read(path: Path) -> list[dict]:
    with gzip.open(path, "rt") as fh:
        return [json.loads(line) for line in fh]


def test_stop_flushes_complete_file(tmp_path: Path) -> None:
    writer = capture.RawCaptureWriter(tmp_path, retention_days=7)
    writer.start()
    for i in range(5):
        writer.write("10.0.0.1", bytes([i]) * 10)
    writer.stop()
    writer.join()
    (file,) = tmp_path.glob("capture-*.jsonl.gz")
    assert [bytes.fromhex(r["hex"]) for r in _read(file)] == [bytes([i]) * 10 for i in range(5)]


def test_file_readable_without_clean_stop(tmp_path: Path, monkeypatch) -> None:
    """Data written before a crash stays readable (complete gzip members)."""
    monkeypatch.setattr(capture, "FLUSH_SECONDS", 0.2)
    writer = capture.RawCaptureWriter(tmp_path, retention_days=7)
    writer.start()
    writer.write("10.0.0.1", b"first")
    time.sleep(0.6)
    writer.write("10.0.0.1", b"second")
    time.sleep(0.6)
    # no stop(): simulate Home Assistant being killed
    (file,) = tmp_path.glob("capture-*.jsonl.gz")
    assert [bytes.fromhex(r["hex"]) for r in _read(file)] == [b"first", b"second"]
    writer.stop()
    writer.join()


def test_old_files_are_removed(tmp_path: Path) -> None:
    old = tmp_path / "capture-2000-01-01.jsonl.gz"
    old.write_bytes(gzip.compress(b"{}\n"))
    today = tmp_path / f"capture-{datetime.now(UTC):%Y-%m-%d}.jsonl.gz"
    writer = capture.RawCaptureWriter(tmp_path, retention_days=7)
    writer.start()
    writer.write("10.0.0.1", b"x")
    writer.stop()
    writer.join()
    assert not old.exists()
    assert today.exists()
