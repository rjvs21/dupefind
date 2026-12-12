"""Undo history: a record of where every removed file went.

Stored as one JSON object per line (append-only), next to the activity log.
Record types: "batch" (one deletion run), "item" (one file moved), and
"restored" (one file put back).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .log import log_path


def journal_path() -> Path:
    return log_path().parent / "undo.jsonl"


class Journal:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else journal_path()
        self.failed = False  # set if the history could not be written

    def _append(self, record: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except (OSError, ValueError):
            self.failed = True

    def _records(self) -> list:
        records = []
        try:
            with open(self.path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        records.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        return records

    def start_batch(self, command: str) -> str:
        batch_id = time.strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex()
        self._append({"type": "batch", "id": batch_id, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "command": command})
        return batch_id

    def record(self, batch_id: str, original: str, kind: str, location: str, size: int) -> None:
        self._append({
            "type": "item", "batch": batch_id, "original": os.path.abspath(original),
            "kind": kind, "location": location, "size": size,
        })

    def restored(self, batch_id: str, original: str, note: str = "") -> None:
        """Mark a file as dealt with (put back, or nothing more dupefind can do)."""
        self._append({"type": "restored", "batch": batch_id, "original": original, "note": note})

    def latest_pending(self):
        """Return (batch record, [items still in the Trash]) for the newest batch with any, else None."""
        batches, items, done = {}, {}, set()
        order = []
        for rec in self._records():
            kind = rec.get("type")
            if kind == "batch":
                batches[rec["id"]] = rec
                order.append(rec["id"])
            elif kind == "item":
                items.setdefault(rec["batch"], []).append(rec)
            elif kind == "restored":
                done.add((rec["batch"], rec["original"]))
        for batch_id in reversed(order):
            pending = [i for i in items.get(batch_id, []) if (batch_id, i["original"]) not in done]
            if pending:
                return batches[batch_id], pending
        return None

    def pending_batches(self) -> int:
        """How many deletion runs still have files that can be restored."""
        count = 0
        batches, items, done, order = {}, {}, set(), []
        for rec in self._records():
            kind = rec.get("type")
            if kind == "batch":
                order.append(rec["id"])
            elif kind == "item":
                items.setdefault(rec["batch"], []).append(rec)
            elif kind == "restored":
                done.add((rec["batch"], rec["original"]))
        for batch_id in order:
            if any((batch_id, i["original"]) not in done for i in items.get(batch_id, [])):
                count += 1
        return count
