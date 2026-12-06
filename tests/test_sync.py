import json
from datetime import datetime, timedelta, timezone

import pytest

from s4sync.entities import BUSINESS_PARTNER as BP, overlap_start
from s4sync.odata import ODataError, format_date
from s4sync.quality import check
from s4sync.store import LocalStore
from s4sync.sync import sync
from tests.helpers import NOW, client, service


def test_full_then_idempotent_rerun(tmp_path):
    svc, store = service(n=120), LocalStore(tmp_path)
    r1 = sync(client(svc), BP, store, now=NOW)
    assert (r1.mode, r1.fetched, r1.written, r1.unchanged, r1.rejected, r1.pages) == ("full", 120, 120, 0, 0, 3)
    assert len(store.records("business_partner")) == 120
    r2 = sync(client(svc), BP, store, now=NOW + timedelta(hours=1))
    assert r2.mode == "delta" and r2.written == 0 and r2.fetched == r2.unchanged
    assert r2.fetched < 120          # the filter narrowed the read


def test_delta_picks_up_changes_and_new_records(tmp_path):
    svc, store = service(n=80), LocalStore(tmp_path)
    sync(client(svc), BP, store, now=NOW)
    later = NOW + timedelta(days=2)
    svc.change("1000003", later, BusinessPartnerFullName="Renamed GmbH", BusinessPartnerCategory="2")
    new = dict(svc.records["1000004"], BusinessPartner="1999999", BusinessPartnerFullName="Neu AG",
               BusinessPartnerCategory="2", CreationDate=format_date(later.replace(hour=0, minute=0, second=0, microsecond=0)),
               LastChangeDate=None, LastChangeTime="PT00H00M00S")
    svc.add(new)
    r = sync(client(svc), BP, store, now=later + timedelta(hours=1))
    recs = store.records("business_partner")
    assert r.written == 2 and recs["1000003"]["name"] == "Renamed GmbH" and recs["1999999"]["name"] == "Neu AG"
    assert r.watermark_after == later.isoformat()
    assert "LastChangeDate%20ge" in svc.requests[-1] and "CreationDate%20ge" in svc.requests[-1]


def test_older_version_never_overwrites_newer(tmp_path):
    store = LocalStore(tmp_path)
    t1, t2 = NOW, NOW + timedelta(hours=1)
    assert store.upsert("e", "k", {"v": 2}, t2)
    assert not store.upsert("e", "k", {"v": 1}, t1)
    assert not store.upsert("e", "k", {"v": 2}, t2)
    assert store.records("e")["k"]["v"] == 2


def test_failed_run_keeps_the_old_watermark_and_next_run_recovers(tmp_path):
    svc, store = service(n=120), LocalStore(tmp_path)
    sync(client(svc), BP, store, now=NOW)
    before = store.get_checkpoint("business_partner")
    svc.change("1000010", NOW + timedelta(days=1), BusinessPartnerFullName="Changed")
    svc.fail_next(503, 503, 503)                        # the service is down for this run
    with pytest.raises(ODataError):
        sync(client(svc, max_retries=2), BP, store, now=NOW + timedelta(days=1, hours=1))
    assert store.get_checkpoint("business_partner") == before
    svc.failures.clear()
    r = sync(client(svc), BP, store, now=NOW + timedelta(days=1, hours=2))
    assert store.records("business_partner")["1000010"]["name"] == "Changed" and r.written >= 1


def test_retries_are_reported(tmp_path):
    svc = service(n=30)
    svc.fail_next(429)
    r = sync(client(svc), BP, LocalStore(tmp_path), now=NOW)
    assert r.retries == 1 and r.written == 30


def test_rejected_records_are_kept_with_reasons(tmp_path):
    svc, store = service(n=10), LocalStore(tmp_path)
    svc.records["1000001"]["BusinessPartnerFullName"] = "  "
    svc.records["1000002"]["BusinessPartnerCategory"] = "9"
    r = sync(client(svc), BP, store, now=NOW)
    assert r.rejected == 2 and r.written == 8
    assert r.problems == {"missing BusinessPartnerFullName": 1, "unknown BusinessPartnerCategory '9'": 1}
    lines = [json.loads(l) for l in next((tmp_path / "rejected" / "business_partner").glob("*.jsonl")).read_text().splitlines()]
    assert {l["key"] for l in lines} == {"1000001", "1000002"}


def test_raw_pages_are_archived_by_day(tmp_path):
    svc = service(n=60, page_size=25)
    sync(client(svc), BP, LocalStore(tmp_path), now=NOW)
    files = sorted((tmp_path / "raw" / "business_partner" / "dt=2026-12-01").glob("*.json"))
    assert [f.name for f in files] == [f"2026-12-01T120000Z-p000{i}.json" for i in (1, 2, 3)]
    assert len(json.loads(files[0].read_text())) == 25


def test_full_flag_ignores_checkpoint(tmp_path):
    svc, store = service(n=20), LocalStore(tmp_path)
    sync(client(svc), BP, store, now=NOW)
    r = sync(client(svc), BP, store, now=NOW, full=True)
    assert r.mode == "full" and r.fetched == 20 and r.unchanged == 20


def test_overlap_start_is_start_of_day_minus_overlap():
    wm = datetime(2026, 3, 10, 15, 30, tzinfo=timezone.utc)
    assert overlap_start(wm, timedelta(days=1)) == datetime(2026, 3, 9, tzinfo=timezone.utc)
    assert overlap_start(None, timedelta(days=1)) is None


def _raw(**kw):
    base = {"BusinessPartner": "1", "BusinessPartnerCategory": "1", "BusinessPartnerFullName": "A B",
            "CreationDate": "/Date(1767225600000)/", "LastChangeDate": "/Date(1767312000000)/", "LastChangeTime": "PT08H15M00S"}
    return {**base, **kw}


def test_quality_clean_record_and_stamp():
    c = check(_raw(), BP, NOW)
    assert c.ok and c.record["category"] == "person" and c.record["changed"] == "2026-01-02T08:15:00+00:00"
    assert c.record["created"] == "2026-01-01"


def test_quality_falls_back_to_creation_date():
    c = check(_raw(LastChangeDate=None), BP, NOW)
    assert c.ok and c.record["changed"] == "2026-01-01T00:00:00+00:00"


@pytest.mark.parametrize("kw,problem", [
    ({"BusinessPartner": ""}, "missing key BusinessPartner"),
    ({"CreationDate": None, "LastChangeDate": None}, "no CreationDate or LastChangeDate"),
    ({"LastChangeDate": "/Date(1893456000000)/"}, "is in the future"),
    ({"CreationDate": "/Date(1767398400000)/"}, "created after last change"),
    ({"LastChangeDate": "2026-01-02"}, "not an OData V2 date"),
])
def test_quality_problems(kw, problem):
    c = check(_raw(**kw), BP, NOW)
    assert not c.ok and any(problem in p for p in c.problems)


def test_failure_on_a_later_page_keeps_the_watermark(tmp_path):
    svc, store = service(n=120, page_size=20), LocalStore(tmp_path)
    svc.fail_next(None, 503, 503, 503)                  # page 1 succeeds, page 2 never does
    with pytest.raises(ODataError):
        sync(client(svc, max_retries=2), BP, store, now=NOW)
    assert store.get_checkpoint("business_partner") is None
    assert len(store.records("business_partner")) == 20  # page 1 kept; a re-run skips it by version


def test_never_changed_new_record_is_found_by_delta(tmp_path):
    svc, store = service(n=30), LocalStore(tmp_path)
    sync(client(svc), BP, store, now=NOW)
    day = (NOW + timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)
    svc.add({"BusinessPartner": "1888888", "BusinessPartnerCategory": "1", "BusinessPartnerFullName": "Neu Person",
             "BusinessPartnerGrouping": "BP01", "BusinessPartnerIsBlocked": False,
             "CreationDate": format_date(day), "LastChangeDate": None, "LastChangeTime": "PT00H00M00S"})
    r = sync(client(svc), BP, store, now=day + timedelta(hours=9))
    assert r.written == 1 and "1888888" in store.records("business_partner")
