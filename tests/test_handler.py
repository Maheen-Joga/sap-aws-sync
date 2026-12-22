"""The Lambda handler end to end: SSM key, simulated SAP, S3 and DynamoDB on moto."""
import boto3
import pytest
from moto import mock_aws

import s4sync.handler as h
from tests.helpers import client, service

REGION = "eu-north-1"


@pytest.fixture
def env(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": REGION,
                 "AWS_REGION": REGION, "S4SYNC_BUCKET": "s4sync-data-test", "S4SYNC_TABLE": "s4sync-records",
                 "S4SYNC_KEY_PARAM": "/s4sync/sap_api_key"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        s = boto3.session.Session(region_name=REGION)
        s.client("s3").create_bucket(Bucket="s4sync-data-test", CreateBucketConfiguration={"LocationConstraint": REGION})
        s.client("dynamodb").create_table(TableName="s4sync-records", KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                                          AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                                          BillingMode="PAY_PER_REQUEST")
        s.client("ssm").put_parameter(Name="/s4sync/sap_api_key", Value="secret-key", Type="SecureString")
        svc = service(n=40)
        seen = {}

        def fake_client(url, key):
            seen["url"], seen["key"] = url, key
            return client(svc)

        monkeypatch.setattr(h, "make_client", fake_client)
        yield svc, seen, s


def test_handler_runs_a_sync_with_the_key_from_ssm(env):
    svc, seen, s = env
    r = h.lambda_handler({}, None)["runs"][0]
    assert r["written"] == 40 and r["mode"] == "full"
    assert seen["key"] == "secret-key" and seen["url"].endswith("/API_BUSINESS_PARTNER")
    items = s.client("dynamodb").scan(TableName="s4sync-records")["Count"]
    assert items == 41                       # 40 records + 1 checkpoint


def test_second_run_is_a_delta(env):
    h.lambda_handler({}, None)
    r = h.lambda_handler({}, None)["runs"][0]
    assert r["mode"] == "delta" and r["written"] == 0


def test_full_flag_in_event(env):
    h.lambda_handler({}, None)
    assert h.lambda_handler({"full": True}, None)["runs"][0]["mode"] == "full"


def test_replaced_key_is_used_on_the_next_run(env):
    # Regression: the key used to be cached per container, so a key replaced in
    # SSM was ignored until Lambda recycled the container.
    class SSM:
        value = "old-key"

        def get_parameter(self, **kw):
            assert kw["WithDecryption"] is True
            return {"Parameter": {"Value": self.value}}

    ssm = SSM()
    assert h.api_key("/p", ssm=ssm) == "old-key"
    ssm.value = "new-key\n"
    assert h.api_key("/p", ssm=ssm) == "new-key"


def test_failure_raises_so_lambda_counts_an_error(env):
    svc, _, _ = env
    svc.fail_next(503, 503, 503, 503, 503)
    with pytest.raises(Exception):
        h.lambda_handler({}, None)
