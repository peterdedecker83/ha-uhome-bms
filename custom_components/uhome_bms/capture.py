"""Raw capture of the BMS byte stream to daily gzip files.

All file I/O happens in one dedicated thread so the Home Assistant event
loop is never blocked. Each line in a ``capture-YYYY-MM-DD.jsonl.gz`` file is
a JSON object ``{"t": "<ISO timestamp>", "peer": "<ip>", "hex": "<bytes>"}``
(the file is a series of complete gzip members, one per minute)
holding one chunk exactly as received from the TCP socket (before framing,
unescaping or decoding), so captures can be re-decoded later with a better
decoder (see ``tools/decode_capture.py``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import gzip
import json
import logging
from pathlib import Path
import queue
import threading
import time

_LOGGER = logging.getLogger(__name__)

_STOP = object()
FLUSH_SECONDS = 60


class RawCaptureWriter:
    """Thread-backed writer. Thread-safe ``write`` that never blocks."""

    def __init__(self, directory: Path, retention_days: int) -> None:
        """Initialize the writer (does not start the thread)."""
        self.directory = directory
        self.retention_days = retention_days
        self._queue: queue.Queue[object] = queue.Queue(maxsize=10000)
        self._thread: threading.Thread | None = None
        self.dropped = 0
        self.written_chunks = 0

    @property
    def running(self) -> bool:
        """True while the writer thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the writer thread."""
        if self.running:
            return
        self._thread = threading.Thread(
            target=self._run, name="uhome_bms_capture", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Ask the thread to flush and stop (non-blocking)."""
        if self.running:
            self._queue.put(_STOP)

    def join(self, timeout: float = 5.0) -> None:
        """Wait for the thread (call from an executor, not the event loop)."""
        if self._thread is not None:
            self._thread.join(timeout)

    def write(self, peer: str, data: bytes) -> None:
        """Queue one received chunk."""
        if not self.running:
            return
        try:
            self._queue.put_nowait((datetime.now(UTC), peer, data))
        except queue.Full:
            self.dropped += 1

    def _run(self) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            _LOGGER.error("Cannot create capture directory %s: %s", self.directory, err)
            return
        self._cleanup()
        # Lines are collected per day and written as one *complete* gzip
        # member at least every FLUSH_SECONDS. A member is never left open,
        # so a file stays readable even if Home Assistant is killed; at most
        # the last FLUSH_SECONDS of data are lost.
        batch: dict[str, list[bytes]] = {}
        deadline = time.monotonic() + FLUSH_SECONDS
        stop = False
        while not stop:
            try:
                item = self._queue.get(timeout=max(deadline - time.monotonic(), 0.1))
            except queue.Empty:
                item = None
            if item is _STOP:
                stop = True
            elif item is not None:
                when, peer, data = item  # type: ignore[misc]
                line = json.dumps({"t": when.isoformat(), "peer": peer, "hex": data.hex()})
                batch.setdefault(when.strftime("%Y-%m-%d"), []).append(line.encode() + b"\n")
            if stop or time.monotonic() >= deadline:
                if not self._write(batch):
                    return
                batch = {}
                deadline = time.monotonic() + FLUSH_SECONDS

    def _write(self, batch: dict[str, list[bytes]]) -> bool:
        """Append each day's lines as one complete gzip member."""
        for day, lines in batch.items():
            path = self.directory / f"capture-{day}.jsonl.gz"
            try:
                new_day = not path.exists()
                with gzip.open(path, "ab") as handle:
                    handle.write(b"".join(lines))
            except OSError as err:
                _LOGGER.error("Raw capture stopped after write error: %s", err)
                return False
            self.written_chunks += len(lines)
            if new_day:
                self._cleanup()
        return True

    def _cleanup(self) -> None:
        """Delete capture files older than the retention period."""
        cutoff = datetime.now(UTC) - timedelta(days=self.retention_days)
        for path in self.directory.glob("capture-*.jsonl.gz"):
            try:
                day = datetime.strptime(path.name[8:18], "%Y-%m-%d").replace(
                    tzinfo=UTC
                )
            except ValueError:
                continue
            if day < cutoff - timedelta(days=1):
                try:
                    path.unlink()
                    _LOGGER.debug("Removed old capture %s", path)
                except OSError as err:
                    _LOGGER.warning("Could not remove %s: %s", path, err)
