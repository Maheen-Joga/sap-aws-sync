import json
from datetime import date, datetime, timedelta, timezone

import pytest

from s4sync.odata import ODataClient, ODataError, Response, date_literal, format_date, parse_date, parse_time
from tests.helpers import client, service


def test_pages_follow_next_links_until_absent():
    svc = service(n=120, page_size=50)
    c = client(svc)
    pages = list(c.pages("A_BusinessPartner"))
    assert [len(p) for p in pages] == [50, 50, 20]
    assert c.stats.pages == 3 and c.stats.requests == 3
    assert len({r["BusinessPartner"] for p in pages for r in p}) == 120


def test_relative_next_links_are_resolved_against_the_service():
    svc = service(n=60, page_size=25, relative_next=True)
    c = client(svc)
    assert len(c.read_all("A_BusinessPartner")) == 60
    assert all(u.startswith(svc.service_url + "/A_BusinessPartner?") for u in svc.requests)


def test_root_relative_next_link():
    calls = []

    def transport(url, headers):
        calls.append(url)
        if len(calls) == 1:
            return Response(200, json.dumps({"d": {"results": [{"a": 1}], "__next": "/svc/E?$skiptoken=1"}}).encode())
        return Response(200, json.dumps({"d": {"results": [{"a": 2}]}}).encode())

    c = ODataClient("https://host.example/svc", transport=transport)
    assert c.read_all("E") == [{"a": 1}, {"a": 2}]
    assert calls[1] == "https://host.example/svc/E?$skiptoken=1"


def test_api_key_header_and_json_format():
    svc = service(n=1)
    client(svc).read_all("A_BusinessPartner")
    assert svc.headers_seen[0]["APIKey"] == "test-key" and svc.headers_seen[0]["Accept"] == "application/json"
    assert "$format=json" in svc.requests[0]


def test_query_is_encoded_without_raw_spaces():
    c = ODataClient("https://h.example/svc")
    url = c.url("A_BusinessPartner", **{"$filter": "LastChangeDate ge datetime'2026-01-01T00:00:00'"})
    assert " " not in url and "$filter=LastChangeDate%20ge%20datetime'2026-01-01T00:00:00'" in url


def test_retries_429_503_and_network_then_succeeds():
    svc = service(n=10)
    svc.fail_next(429, 503, "network")
    waits = []
    c = client(svc, sleep=waits.append, backoff=1.0)
    assert len(c.read_all("A_BusinessPartner")) == 10
    assert c.stats.retries == 3
    assert waits == [2.0, 2.0, 4.0]   # Retry-After 2 beats backoff 1; then 2, 4


def test_gives_up_after_max_retries_with_sap_message():
    svc = service(n=10)
    svc.fail_next(503, 503, 503)
    c = client(svc, max_retries=2)
    with pytest.raises(ODataError) as e:
        c.read_all("A_BusinessPartner")
    assert e.value.status == 503 and "simulated HTTP 503" in str(e.value)


def test_client_errors_are_not_retried():
    svc = service(n=10)
    svc.fail_next(400)
    c = client(svc)
    with pytest.raises(ODataError) as e:
        c.read_all("A_BusinessPartner")
    assert e.value.status == 400 and c.stats.retries == 0


def test_non_json_body_is_a_clear_error():
    svc = service(n=10)
    svc.fail_next("garbage")
    with pytest.raises(ODataError, match="not JSON"):
        client(svc).read_all("A_BusinessPartner")


def test_unexpected_shape_and_paging_loop():
    same = lambda url, h: Response(200, json.dumps({"d": {"results": [], "__next": "https://h.example/svc/E?x=1"}}).encode())
    with pytest.raises(ODataError, match="same next link"):
        list(ODataClient("https://h.example/svc", transport=same).pages("E", x="1"))
    shape = lambda url, h: Response(200, b'{"value": []}')
    with pytest.raises(ODataError, match="no d.results"):
        ODataClient("https://h.example/svc", transport=shape).read_all("E")


def test_max_pages_guard():
    svc = service(n=100, page_size=10)
    with pytest.raises(ODataError, match="stopped after 3 pages"):
        client(svc, max_pages=3).read_all("A_BusinessPartner")


def test_error_without_sap_body():
    t = lambda url, h: Response(404, b"Not Found")
    with pytest.raises(ODataError) as e:
        ODataClient("https://h.example/svc", transport=t).read_all("E")
    assert e.value.message == "Not Found"


def test_parse_date_time_and_literals():
    assert parse_date("/Date(0)/") == datetime(1970, 1, 1, tzinfo=timezone.utc)
    assert parse_date("/Date(1764547200000+0060)/") == datetime(2025, 12, 1, tzinfo=timezone.utc)
    assert parse_date(None) is None and parse_time("") is None
    assert parse_time("PT10H30M05S") == timedelta(hours=10, minutes=30, seconds=5)
    assert parse_time("PT00H00M00S") == timedelta(0)
    for bad in ("2026-01-01", "/Date(x)/"):
        with pytest.raises(ValueError):
            parse_date(bad)
    with pytest.raises(ValueError):
        parse_time("10:30")
    assert date_literal(date(2026, 3, 1)) == "datetime'2026-03-01T00:00:00'"
    assert date_literal(datetime(2026, 3, 1, 9, 5, tzinfo=timezone.utc)) == "datetime'2026-03-01T09:05:00'"
    dt = datetime(2026, 5, 4, 3, 2, 1, tzinfo=timezone.utc)
    assert parse_date(format_date(dt)) == dt


def test_gzip_responses_are_unpacked():
    # Regression: the live SAP sandbox answered with a gzip body, which failed
    # as "response is not JSON" on the first real run.
    import gzip
    from s4sync.odata import _unpack
    raw = b'{"d": {"results": []}}'
    assert _unpack(gzip.compress(raw), {"Content-Encoding": "gzip"}) == raw
    assert _unpack(gzip.compress(raw), {}) == raw          # compressed but not labelled
    assert _unpack(raw, {"content-encoding": "identity"}) == raw
