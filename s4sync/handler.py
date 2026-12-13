"""AWS Lambda entry point: one scheduled sync run.

Configuration comes from environment variables set by Terraform:

    S4SYNC_BUCKET      S3 bucket for raw pages and rejects
    S4SYNC_TABLE       DynamoDB table for current records and checkpoints
    S4SYNC_KEY_PARAM   SSM parameter (SecureString) holding the SAP API key
    S4SYNC_ENTITY      entity to sync (default business_partner)
    S4SYNC_ROOT        OData root (default: the SAP sandbox)

The API key is read from SSM at the start of every run and never stored. Runs
are hours apart, so one extra SSM call costs nothing, and a replaced key takes
effect on the very next run instead of after the container is recycled. A
failed run raises, so Lambda counts it as an error and the CloudWatch alarm
fires; the watermark has not moved, so the next scheduled run retries.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

from .aws import AwsStore
from .entities import ENTITIES, SANDBOX_ROOT, service_url
from .odata import ODataClient
from .sync import sync

log = logging.getLogger("s4sync")
log.setLevel(logging.INFO)

def api_key(param: str, ssm=None) -> str:
    if ssm is None:
        import boto3
        ssm = boto3.client("ssm")
    return ssm.get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"].strip()


def make_client(url: str, key: Optional[str]) -> ODataClient:
    """Separate so tests can swap in the simulated SAP service."""
    return ODataClient(url, api_key=key, backoff=2.0, max_retries=4)


def lambda_handler(event, context) -> dict:
    env = os.environ
    entity = ENTITIES[env.get("S4SYNC_ENTITY", "business_partner")]
    key = api_key(env["S4SYNC_KEY_PARAM"]) if env.get("S4SYNC_KEY_PARAM") else None
    client = make_client(service_url(entity, env.get("S4SYNC_ROOT", SANDBOX_ROOT)), key)
    store = AwsStore(env["S4SYNC_BUCKET"], env["S4SYNC_TABLE"], region=env.get("AWS_REGION", "eu-central-1"))
    full = bool((event or {}).get("full"))
    report = sync(client, entity, store, full=full).to_dict()
    log.info(json.dumps({"event": "sync_finished", **report}))
    return report
