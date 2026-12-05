"""Where synced data goes.

A store keeps four things, and the sync only talks to this interface:

* raw pages, exactly as SAP sent them, kept by date (audit and replay);
* current records, one per key, written only if the change stamp is newer
  (so a re-run, an overlapping delta read or a retried page never writes
  twice or goes backwards);
* rejected records with their problems;
* the checkpoint (watermark) per entity, moved only after a run succeeds.

``LocalStore`` writes plain JSON files and needs nothing else. The AWS store
(S3 + DynamoDB) implements the same methods.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional, Protocol


class Store(Protocol):
    def put_raw(self, entity: str, run_id: str, page: int, records: list[dict]) -> None: ...
    def upsert(self, entity: str, key: str, record: dict, stamp: datetime) -> bool: ...
    def reject(self, entity: str, run_id: str, key: Optional[str], raw: dict, problems: list[str]) -> None: ...
    def get_checkpoint(self, entity: str) -> Optional[datetime]: ...
    def set_checkpoint(self, entity: str, watermark: datetime) -> None: ...


def _write_json(path: Path, data) -> None:
    """Write via a temporary file, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class LocalStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _current(self, entity: str) -> Path:
        return self.root / "current" / f"{entity}.json"

    def records(self, entity: str) -> dict:
        p = self._current(entity)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def put_raw(self, entity, run_id, page, records):
        day = run_id[:10]
        _write_json(self.root / "raw" / entity / f"dt={day}" / f"{run_id}-p{page:04d}.json", records)

    def upsert(self, entity, key, record, stamp) -> bool:
        data = self.records(entity)
        old = data.get(key)
        if old and old["_stamp"] >= stamp.isoformat():
            return False
        data[key] = {**record, "_stamp": stamp.isoformat()}
        _write_json(self._current(entity), data)
        return True

    def reject(self, entity, run_id, key, raw, problems):
        p = self.root / "rejected" / entity / f"{run_id}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "problems": problems, "raw": raw}, ensure_ascii=False) + "\n")

    def get_checkpoint(self, entity):
        p = self.root / "checkpoints" / f"{entity}.json"
        if not p.exists():
            return None
        return datetime.fromisoformat(json.loads(p.read_text(encoding="utf-8"))["watermark"])

    def set_checkpoint(self, entity, watermark):
        _write_json(self.root / "checkpoints" / f"{entity}.json", {"watermark": watermark.isoformat()})
