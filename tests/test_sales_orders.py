"""Sales orders: a second entity with an exact change timestamp and its own checks."""
from datetime import timedelta

import boto3
import pytest
from moto import mock_aws

import s4sync.handler as h
from s4sync.entities import ENTITIES, SALES_ORDER as SO
from s4sync.odata import ODataClient, format_date
from s4sync.quality import check
from s4sync.simulate import SimulatedService, make_sales_orders
from s4sync.store import LocalStore
from s4sync.sync import sync
from tests.helpers import NOW, T0, client, service

REGION = "eu-north-1"


def orders(n=90, page_size=40):
    return SimulatedService(make_sales_orders(n, T0, customers=["1000001", "1000002", "1000003"]),
                            page_size=page_size, entity_set="A_SalesOrder",
                            service_url="https://sandbox.example/API_SALES_ORDER_SRV", key="SalesOrder")


def test_full_and_delta_sync_of_sales_orders(tmp_path):
    svc, store = orders(), LocalStore(tmp_path)
    r1 = sync(client(svc), SO, store, now=NOW)
    assert (r1.fetched, r1.written, r1.rejected) == (90, 90, 0)
    rec = store.records("sales_order")["1000005"]
    assert rec["currency"] == "EUR" and isinstance(rec["net_amount"], float)
    later = NOW + timedelta(days=3, hours=4, minutes=17)
    svc.change("1000005", later, TotalNetAmount="999.99", OverallSDProcessStatus="C")
    r2 = sync(client(svc), SO, store, now=later + timedelta(hours=1))
    assert r2.mode == "delta" and r2.written == 1
    assert store.records("sales_order")["1000005"]["net_amount"] == 999.99
    assert r2.watermark_after == later.isoformat()        # exact time from LastChangeDateTime, not midnight


def test_two_changes_on_the_same_day_keep_the_later_one(tmp_path):
    svc, store = orders(n=5), LocalStore(tmp_path)
    sync(client(svc), SO, store, now=NOW)
    day = NOW + timedelta(days=1)
    svc.change("1000001", day.replace(hour=9), TotalNetAmount="100.00")
    sync(client(svc), SO, store, now=day.replace(hour=10))
    svc.change("1000001", day.replace(hour=15), TotalNetAmount="200.00")
    r = sync(client(svc), SO, store, now=day.replace(hour=16))
    assert r.written == 1 and store.records("sales_order")["1000001"]["net_amount"] == 200.0


@pytest.mark.parametrize("field,value,problem", [
    ("SoldToParty", "", "missing SoldToParty"),
    ("TotalNetAmount", "abc", "TotalNetAmount not a number"),
    ("TotalNetAmount", "-5.00", "negative TotalNetAmount"),
    ("TransactionCurrency", "EURO", "bad TransactionCurrency"),
])
def test_bad_sales_orders_are_rejected_with_a_reason(field, value, problem):
    raw = dict(make_sales_orders(1, T0, customers=["1000001"])[0], **{field: value})
    c = check(raw, SO, NOW)
    assert not c.ok and any(p.startswith(problem) for p in c.problems)


def test_never_changed_order_uses_creation_date():
    raw = dict(make_sales_orders(1, T0, customers=["1000001"])[0], LastChangeDate=None, LastChangeDateTime=None,
               CreationDate=format_date(T0))
    assert SO.stamp(raw) == T0


def test_unknown_entity_name_is_refused():
    assert [e.name for e in h.entities("business_partner, sales_order")] == ["business_partner", "sales_order"]
    with pytest.raises(ValueError, match="unknown entity 'orders'"):
        h.entities("orders")
    assert set(ENTITIES) == {"business_partner", "sales_order"}


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": REGION,
                 "AWS_REGION": REGION, "S4SYNC_BUCKET": "s4sync-data-test", "S4SYNC_TABLE": "s4sync-records",
                 "S4SYNC_ENTITY": "business_partner,sales_order"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("S4SYNC_KEY_PARAM", raising=False)
    with mock_aws():
        s = boto3.session.Session(region_name=REGION)
        s.client("s3").create_bucket(Bucket="s4sync-data-test", CreateBucketConfiguration={"LocationConstraint": REGION})
        s.client("dynamodb").create_table(TableName="s4sync-records", KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                                          AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                                          BillingMode="PAY_PER_REQUEST")
        services = {"API_BUSINESS_PARTNER": service(n=30), "API_SALES_ORDER_SRV": orders(n=20)}
        monkeypatch.setattr(h, "make_client", lambda url, key: client(services[url.rsplit("/", 1)[1]]))
        yield services


def test_handler_syncs_both_entities(aws):
    runs = h.lambda_handler({}, None)["runs"]
    assert [(r["entity"], r["written"]) for r in runs] == [("business_partner", 30), ("sales_order", 20)]


def test_one_failing_entity_does_not_stop_the_other(aws):
    aws["API_SALES_ORDER_SRV"].fail_next(400)
    with pytest.raises(h.SyncFailed, match="sales_order"):
        h.lambda_handler({}, None)
    assert h.lambda_handler({}, None)["runs"][0]["mode"] == "delta"   # partners were stored and checkpointed
