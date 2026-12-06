"""One sync run: read what changed in SAP since the last run, check it, store it.

The watermark (newest change stamp seen) moves only after every page has been
read and stored. If the run fails half-way, the next run reads the same window
again; versioned upserts make that harmless.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from .entities import Entity, overlap_start
from .odata import ODataClient, date_literal
from .quality import check
from .store import Store


@dataclass
class Report:
    entity: str
    run_id: str
    mode: str                     # "full" or "delta"
    since: Optional[str]
    pages: int = 0
    fetched: int = 0
    written: int = 0
    unchanged: int = 0
    rejected: int = 0
    retries: int = 0
    watermark_before: Optional[str] = None
    watermark_after: Optional[str] = None
    problems: dict = field(default_factory=dict)   # problem -> count

    def to_dict(self) -> dict:
        return asdict(self)


def run_id_for(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")


def sync(client: ODataClient, entity: Entity, store: Store, now: Optional[datetime] = None,
         overlap: timedelta = timedelta(days=1), full: bool = False) -> Report:
    now = now or datetime.now(timezone.utc)
    rid = run_id_for(now)
    before = None if full else store.get_checkpoint(entity.name)
    since = overlap_start(before, overlap)
    query = {"$select": ",".join(entity.fields), "$orderby": f"{entity.key} asc"}
    if since is not None:
        # New records that were never changed have no change date, so the
        # filter must also look at the creation date or they are never read.
        lit = date_literal(since)
        query["$filter"] = f"{entity.change_date} ge {lit} or {entity.created} ge {lit}"
    rep = Report(entity.name, rid, "delta" if since else "full", since.isoformat() if since else None,
                 watermark_before=before.isoformat() if before else None)

    newest = before
    for n, page in enumerate(client.pages(entity.entity_set, **query), 1):
        store.put_raw(entity.name, rid, n, page)
        rep.pages, rep.fetched = n, rep.fetched + len(page)
        for raw in page:
            c = check(raw, entity, now)
            if not c.ok:
                rep.rejected += 1
                for p in c.problems:
                    rep.problems[p] = rep.problems.get(p, 0) + 1
                store.reject(entity.name, rid, c.key, raw, c.problems)
                continue
            if store.upsert(entity.name, c.key, c.record, c.stamp):
                rep.written += 1
            else:
                rep.unchanged += 1
            if newest is None or c.stamp > newest:
                newest = c.stamp

    rep.retries = client.stats.retries
    if newest is not None and newest != before:
        store.set_checkpoint(entity.name, newest)
    rep.watermark_after = newest.isoformat() if newest else None
    return rep
