"""A simulated SAP OData V2 service for tests, demos and replay.

It serves business partners or sales orders in the same JSON shape as the SAP sandbox
(``{"d": {"results": [...], "__next": "..."}}``) and behaves like the real
thing in the ways that matter to a sync:

* server-side paging with ``$skiptoken`` next links (absolute or relative);
* ``$filter`` with ``ge datetime'...'`` conditions joined by ``or``, and ``$select``;
* injected failures: 429 with Retry-After, 503, network errors, a bad body;
* changes over time: ``change(...)`` edits records and moves their change stamp,
  so delta syncs have something to find.

The data is generated and every name is invented. It is not SAP data.
"""
from __future__ import annotations

import json
import random
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Optional

from .odata import Response, format_date

FIRST = ["Lena", "Jonas", "Aylin", "Mateo", "Priya", "Noah", "Mia", "Elias", "Sofia", "Arjun", "Hannah", "Luca"]
LAST = ["Becker", "Yilmaz", "Kowalski", "Sharma", "Fischer", "Rossi", "Nguyen", "Wagner", "Hoffmann", "Okafor"]
ORGS = ["Nordlicht Logistik GmbH", "Spreewerk Maschinenbau AG", "Havelblick Handels KG", "Kiezkaffee GmbH",
        "Rheinbogen Software GmbH", "Elbtal Energie eG", "Alpenstrom Services GmbH", "Ostsee Fracht GmbH"]


def _midnight(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _time(dt: datetime) -> str:
    return f"PT{dt.hour:02d}H{dt.minute:02d}M{dt.second:02d}S"


def make_sales_orders(n: int, start: datetime, customers: list[str], seed: int = 11) -> list[dict]:
    """Sales orders for the given customers; about a third were changed after creation."""
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        created = start + timedelta(days=rnd.randint(0, 300), seconds=rnd.randint(0, 86399))
        changed = created + timedelta(days=rnd.randint(0, 20), seconds=rnd.randint(1, 7200)) if rnd.random() < 0.35 else None
        stamp = changed or created
        out.append({
            "SalesOrder": f"{1000000 + i}",
            "SalesOrderType": rnd.choice(["OR", "OR", "OR", "CR"]),
            "SalesOrganization": rnd.choice(["1010", "1710"]),
            "SoldToParty": rnd.choice(customers),
            "TotalNetAmount": f"{rnd.randint(50, 250000) / 100:.2f}",
            "TransactionCurrency": "EUR",
            "OverallSDProcessStatus": rnd.choice(["A", "B", "C"]),
            "CreationDate": format_date(_midnight(created)),
            "LastChangeDate": format_date(_midnight(changed)) if changed else None,
            "LastChangeDateTime": format_date(stamp) if changed else None,
        })
    return out


def make_partners(n: int, start: datetime, seed: int = 7) -> list[dict]:
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        org = rnd.random() < 0.4
        created = start + timedelta(days=rnd.randint(0, 300), seconds=rnd.randint(0, 86399))
        changed = created + timedelta(days=rnd.randint(0, 30), seconds=rnd.randint(0, 3600)) if rnd.random() < 0.7 else None
        out.append({
            "BusinessPartner": f"{1000000 + i}",
            "BusinessPartnerCategory": "2" if org else "1",
            "BusinessPartnerFullName": rnd.choice(ORGS) if org else f"{rnd.choice(FIRST)} {rnd.choice(LAST)}",
            "BusinessPartnerGrouping": "BP02" if org else "BP01",
            "BusinessPartnerIsBlocked": False,
            "CreationDate": format_date(_midnight(created)),
            "LastChangeDate": format_date(_midnight(changed)) if changed else None,
            "LastChangeTime": _time(changed) if changed else "PT00H00M00S",
        })
    return out


_COND = re.compile(r"^(\w+) ge datetime'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)'$")


class SimulatedService:
    def __init__(self, records: list[dict], page_size: int = 50, relative_next: bool = False,
                 entity_set: str = "A_BusinessPartner", service_url: str = "https://sandbox.example/API_BUSINESS_PARTNER",
                 key: str = "BusinessPartner"):
        self.key = key
        self.records = {r[key]: dict(r) for r in records}
        self.page_size, self.relative_next = page_size, relative_next
        self.entity_set, self.service_url = entity_set, service_url.rstrip("/")
        self.failures: list = []   # queue of injected failures, consumed one per request
        self.requests: list[str] = []
        self.headers_seen: list[dict] = []

    # -- failures ---------------------------------------------------------
    def fail_next(self, *kinds) -> None:
        """Queue failures for the next requests: 429, 503, 400, 'network', 'garbage', or None for success."""
        self.failures.extend(kinds)

    # -- changes over time --------------------------------------------------
    def change(self, key: str, when: datetime, **fields) -> None:
        r = self.records[key]
        r.update(fields)
        r["LastChangeDate"] = format_date(_midnight(when))
        if "LastChangeDateTime" in r:
            r["LastChangeDateTime"] = format_date(when)
        else:
            r["LastChangeTime"] = _time(when)

    def add(self, record: dict) -> None:
        self.records[record[self.key]] = dict(record)

    # -- the transport ------------------------------------------------------
    def __call__(self, url: str, headers: dict) -> Response:
        self.requests.append(url)
        self.headers_seen.append(headers)
        if self.failures:
            kind = self.failures.pop(0)
            if kind == "network":
                raise ConnectionError("simulated network failure")
            if kind == 429:
                return Response(429, b'{"error":{"code":"429","message":{"value":"Rate limit exceeded"}}}', {"Retry-After": "2"})
            if kind == "garbage":
                return Response(200, b"<html>maintenance</html>")
            if kind is not None:
                body = json.dumps({"error": {"code": str(kind), "message": {"lang": "en", "value": f"simulated HTTP {kind}"}}})
                return Response(int(kind), body.encode())

        parts = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
        if not parts.path.rstrip("/").endswith(self.entity_set):
            return Response(404, b'{"error":{"code":"404","message":{"value":"Resource not found"}}}')
        rows = sorted(self.records.values(), key=lambda r: r[self.key])
        if "$filter" in q:
            conds = []
            for part in q["$filter"].split(" or "):
                m = _COND.match(part.strip())
                if not m:
                    return Response(400, b'{"error":{"code":"400","message":{"value":"Invalid filter"}}}')
                conds.append((m.group(1), datetime.fromisoformat(m.group(2)).replace(tzinfo=timezone.utc)))
            rows = [r for r in rows if any(r.get(f) and _parse(r[f]) >= t for f, t in conds)]
        skip = int(q.get("$skiptoken", "0"))
        page = rows[skip:skip + self.page_size]
        if "$select" in q:
            keep = q["$select"].split(",")
            page = [{k: r.get(k) for k in keep} for r in page]
        d: dict = {"results": page}
        if skip + self.page_size < len(rows):
            nq = {k: v for k, v in q.items() if k != "$skiptoken"}
            nq["$skiptoken"] = str(skip + self.page_size)
            rel = f"{self.entity_set}?{urllib.parse.urlencode(nq, safe='$,:()/ ')}"
            d["__next"] = rel if self.relative_next else f"{self.service_url}/{rel}"
        return Response(200, json.dumps({"d": d}).encode(), {"Content-Type": "application/json"})


def _parse(v: str) -> datetime:
    ms = int(re.match(r"/Date\((-?\d+)", v).group(1))
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)
