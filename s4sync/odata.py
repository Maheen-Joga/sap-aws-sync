"""A small OData V2 client for SAP S/4HANA APIs.

It does the parts that break in real integrations:

* server-side paging: follows ``d.__next`` until it is absent, whether the
  link is absolute or relative to the service;
* retries: 429 and 5xx responses and network errors are retried with
  exponential backoff, honouring ``Retry-After``; 4xx errors are not retried;
* SAP's error body (``{"error": {"code", "message": {"value"}}}``) is turned
  into a readable exception;
* OData V2 values: ``/Date(ms)/`` dates and ``PT10H30M00S`` times.

The HTTP call itself is a function you pass in (``transport``), so tests and
replay mode can feed recorded responses and the client never needs the
network to be tested.
"""
from __future__ import annotations

import json
import re
import time
import gzip
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterator, Optional


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict = field(default_factory=dict)


Transport = Callable[[str, dict], Response]


class ODataError(Exception):
    """A request failed for good (after retries, or a non-retryable status)."""

    def __init__(self, status: int, code: str, message: str, url: str):
        super().__init__(f"HTTP {status} {code}: {message} ({url})")
        self.status, self.code, self.message, self.url = status, code, message, url


RETRYABLE = {408, 429, 500, 502, 503, 504}


def _unpack(body: bytes, headers: dict) -> bytes:
    """Undo gzip. The SAP API gateway compresses responses even when the
    request does not ask for it, and urllib does not decompress on its own."""
    enc = {k.lower(): v for k, v in headers.items()}.get("content-encoding", "")
    if "gzip" in enc.lower() or body[:2] == b"\x1f\x8b":
        return gzip.decompress(body)
    return body


def urllib_transport(timeout: float = 30.0) -> Transport:
    """The real network transport, standard library only."""

    def send(url: str, headers: dict) -> Response:
        req = urllib.request.Request(url, headers={**headers, "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                h = dict(r.headers)
                return Response(r.status, _unpack(r.read(), h), h)
        except urllib.error.HTTPError as e:
            h = dict(e.headers or {})
            return Response(e.code, _unpack(e.read() or b"", h), h)

    return send


def _error(resp: Response, url: str) -> ODataError:
    code, message = "", resp.body[:200].decode("utf-8", "replace").strip()
    try:
        err = json.loads(resp.body)["error"]
        code = str(err.get("code", ""))
        msg = err.get("message", "")
        message = msg.get("value", "") if isinstance(msg, dict) else str(msg)
    except (ValueError, KeyError, TypeError):
        pass
    return ODataError(resp.status, code, message or "no error body", url)


@dataclass
class Stats:
    requests: int = 0
    retries: int = 0
    pages: int = 0


class ODataClient:
    """Read entity sets from one OData V2 service.

    ``service_url`` is the service root, e.g.
    ``https://sandbox.api.sap.com/s4hanacloud/sap/opu/odata/sap/API_BUSINESS_PARTNER``.
    The API key, if any, is sent in the ``APIKey`` header the SAP sandbox expects.
    """

    def __init__(self, service_url: str, api_key: Optional[str] = None, transport: Optional[Transport] = None,
                 max_retries: int = 4, backoff: float = 1.0, max_pages: int = 1000,
                 sleep: Callable[[float], None] = time.sleep):
        self.service_url = service_url.rstrip("/")
        self.headers = {"Accept": "application/json"}
        if api_key:
            self.headers["APIKey"] = api_key
        self.transport = transport or urllib_transport()
        self.max_retries, self.backoff, self.max_pages, self.sleep = max_retries, backoff, max_pages, sleep
        self.stats = Stats()

    def url(self, entity_set: str, **query: str) -> str:
        q = {"$format": "json", **{k: v for k, v in query.items() if v is not None}}
        return f"{self.service_url}/{entity_set}?" + urllib.parse.urlencode(q, safe="$',:()/", quote_via=urllib.parse.quote)

    def _get(self, url: str) -> dict:
        attempt = 0
        while True:
            self.stats.requests += 1
            try:
                resp = self.transport(url, dict(self.headers))
            except OSError as e:  # network down, DNS, timeout
                resp = Response(0, str(e).encode())
            if 200 <= resp.status < 300:
                try:
                    return json.loads(resp.body)
                except ValueError as e:
                    raise ODataError(resp.status, "BAD_JSON", f"response is not JSON: {e}", url) from None
            retryable = resp.status in RETRYABLE or resp.status == 0
            if not retryable or attempt >= self.max_retries:
                raise _error(resp, url)
            wait = self.backoff * (2 ** attempt)
            ra = {k.lower(): v for k, v in resp.headers.items()}.get("retry-after")
            if ra and ra.strip().isdigit():
                wait = max(wait, float(ra))
            self.stats.retries += 1
            self.sleep(min(wait, 60.0))
            attempt += 1

    def pages(self, entity_set: str, **query: str) -> Iterator[list[dict]]:
        """Yield one list of records per page, following __next links."""
        url: Optional[str] = self.url(entity_set, **query)
        seen = set()
        while url:
            if url in seen:
                raise ODataError(0, "PAGING_LOOP", "the server returned the same next link twice", url)
            if self.stats.pages >= self.max_pages:
                raise ODataError(0, "TOO_MANY_PAGES", f"stopped after {self.max_pages} pages", url)
            seen.add(url)
            data = self._get(url)
            d = data.get("d", data)
            results = d.get("results") if isinstance(d, dict) else None
            if results is None:
                raise ODataError(200, "UNEXPECTED_SHAPE", "no d.results in the response", url)
            self.stats.pages += 1
            yield results
            nxt = d.get("__next")
            url = self._absolute(nxt, url) if nxt else None

    def _absolute(self, link: str, current: str) -> str:
        if urllib.parse.urlsplit(link).scheme:
            return link
        if link.startswith("/"):
            return urllib.parse.urljoin(current, link)
        return f"{self.service_url}/{link}"

    def read_all(self, entity_set: str, **query: str) -> list[dict]:
        return [r for page in self.pages(entity_set, **query) for r in page]


# ---------------------------------------------------------------- OData V2 values

_DATE = re.compile(r"^/Date\((-?\d+)([+-]\d{4})?\)/$")
_TIME = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.\d+)?S)?$")


def parse_date(value: Optional[str]) -> Optional[datetime]:
    """'/Date(1700000000000)/' -> aware UTC datetime.

    The milliseconds are UTC. An Edm.DateTimeOffset value may add an offset
    suffix such as +0060 (minutes); it only says which zone the value was
    entered in, so it does not change the instant."""
    if value in (None, ""):
        return None
    m = _DATE.match(value)
    if not m:
        raise ValueError(f"not an OData V2 date: {value!r}")
    dt = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(m.group(1)))
    return dt


def parse_time(value: Optional[str]) -> Optional[timedelta]:
    """'PT10H30M05S' -> timedelta(hours=10, minutes=30, seconds=5)."""
    if value in (None, ""):
        return None
    m = _TIME.match(value)
    if not m or value == "PT":
        raise ValueError(f"not an OData V2 time: {value!r}")
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    return timedelta(hours=h, minutes=mi, seconds=s)


def date_literal(d: date | datetime) -> str:
    """Filter literal for Edm.DateTime: datetime'2026-12-01T00:00:00'."""
    if isinstance(d, datetime):
        d = d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d
        return f"datetime'{d.strftime('%Y-%m-%dT%H:%M:%S')}'"
    return f"datetime'{d.isoformat()}T00:00:00'"


def format_date(dt: datetime) -> str:
    """Inverse of parse_date, for building fixtures and replay data."""
    ms = int((dt - datetime(1970, 1, 1, tzinfo=timezone.utc)).total_seconds() * 1000)
    return f"/Date({ms})/"
