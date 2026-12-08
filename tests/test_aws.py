"""AwsStore against moto (mocked S3 and DynamoDB). No AWS account needed."""
import json
from datetime import timedelta

import boto3
import pytest
from moto import mock_aws

from s4sync.aws import AwsStore
from s4sync.entities import BUSINESS_PARTNER as BP
from s4sync.sync import sync
from tests.helpers import NOW, client, service

REGION = "eu-central-1"


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": REGION}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        s = boto3.session.Session(region_name=REGION)
        s.client("s3").create_bucket(Bucket="raw-bucket", CreateBucketConfiguration={"LocationConstraint": REGION})
        s.client("dynamodb").create_table(TableName="records", KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                                          AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                                          BillingMode="PAY_PER_REQUEST")
        yield AwsStore("raw-bucket", "records", session=s), s


def test_sync_into_s3_and_dynamodb(aws):
    store, s = aws
    svc = service(n=60, page_size=25)
    svc.records["1000005"]["BusinessPartnerFullName"] = ""
    r = sync(client(svc), BP, store, now=NOW)
    assert (r.written, r.rejected, r.pages) == (59, 1, 3)
    keys = [o["Key"] for o in s.client("s3").list_objects_v2(Bucket="raw-bucket")["Contents"]]
    assert sum(k.startswith("raw/business_partner/dt=2026-12-01/") for k in keys) == 3
    assert any(k.startswith("rejected/business_partner/dt=2026-12-01/") and k.endswith("-1000005.json") for k in keys)
    assert store.get("business_partner", "1000001")["id"] == "1000001"
    assert store.get_checkpoint("business_partner").isoformat() == r.watermark_after


def test_conditional_write_blocks_older_versions(aws):
    store, _ = aws
    assert store.upsert("e", "k", {"v": 2}, NOW)
    assert not store.upsert("e", "k", {"v": 1}, NOW - timedelta(hours=1))
    assert not store.upsert("e", "k", {"v": 2}, NOW)
    assert store.upsert("e", "k", {"v": 3}, NOW + timedelta(seconds=1))
    assert store.get("e", "k") == {"v": 3}


def test_objects_are_encrypted_and_json(aws):
    store, s = aws
    store.put_raw("e", "2026-12-01T120000Z", 1, [{"a": "ä"}])
    obj = s.client("s3").get_object(Bucket="raw-bucket", Key="raw/e/dt=2026-12-01/2026-12-01T120000Z-p0001.json")
    assert obj["ServerSideEncryption"] == "AES256" and json.loads(obj["Body"].read()) == [{"a": "ä"}]


def test_rerun_on_aws_writes_nothing_new(aws):
    store, _ = aws
    svc = service(n=40)
    sync(client(svc), BP, store, now=NOW)
    r = sync(client(svc), BP, store, now=NOW + timedelta(hours=1))
    assert r.written == 0 and r.unchanged == r.fetched > 0
