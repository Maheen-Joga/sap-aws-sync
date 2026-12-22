"""AWS Lambda entry point: one scheduled sync run.

Configuration comes from environment variables set by Terraform:

    S4SYNC_BUCKET      S3 bucket for raw pages and rejects
    S4SYNC_TABLE       DynamoDB table for current records and checkpoints
    S4SYNC_KEY_PARAM   SSM parameter (SecureString) holding the SAP API key
    S4SYNC_ENTITY      entities to sync, comma-separated (default business_partner)
    S4SYNC_ROOT        OData root (default: the SAP sandbox)

The API key is read from SSM at the start of every run and never stored. Runs
are hours apart, so one extra SSM call costs nothing, and a replaced key takes
effect on the very next run instead of after the container is recycled. A
failed run raises, so Lambda counts it as an error and the CloudWatch alarm
fires; the watermark has not moved, so the next scheduled run retries.

Each entity syncs on its own: if sales orders fail, business partners are
still synced, and the run raises at the end so the failure is not hidden.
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


class SyncFailed(RuntimeError):
    """At least one entity failed; the others were synced."""


def entities(value: Optional[str]) -> list:
    names = [n.strip() for n in (value or "business_partner").split(",") if n.strip()]
    unknown = [n for n in names if n not in ENTITIES]
    if unknown:
        raise ValueError(f"unknown entity {unknown[0]!r}; known: {', '.join(sorted(ENTITIES))}")
    return [ENTITIES[n] for n in names]


def lambda_handler(event, context) -> dict:
    env = os.environ
    key = api_key(env["S4SYNC_KEY_PARAM"]) if env.get("S4SYNC_KEY_PARAM") else None
    store = AwsStore(env["S4SYNC_BUCKET"], env["S4SYNC_TABLE"], region=env.get("AWS_REGION", "eu-central-1"))
    full = bool((event or {}).get("full"))
    runs, failed = [], []
    for entity in entities(env.get("S4SYNC_ENTITY")):
        client = make_client(service_url(entity, env.get("S4SYNC_ROOT", SANDBOX_ROOT)), key)
        try:
            report = sync(client, entity, store, full=full).to_dict()
        except Exception as e:  # noqa: BLE001  (report it, then fail the run below)
            log.error(json.dumps({"event": "sync_failed", "entity": entity.name, "error": str(e)}))
            failed.append(f"{entity.name}: {e}")
            continue
        log.info(json.dumps({"event": "sync_finished", **report}))
        runs.append(report)
    if failed:
        raise SyncFailed("; ".join(failed))
    return {"runs": runs}
