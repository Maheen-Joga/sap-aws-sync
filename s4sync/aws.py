"""The AWS store: S3 for raw pages and rejects, DynamoDB for current records and checkpoints.

Same interface as ``LocalStore``. Two details carry the correctness:

* DynamoDB writes are conditional (``attribute_not_exists(pk) OR stamp < :s``),
  so two overlapping runs or a retried page can never write an older version
  over a newer one, and the check happens in one atomic request;
* S3 keys are partitioned by entity and day (``raw/<entity>/dt=YYYY-MM-DD/``),
  which is what Athena or Glue expect if the raw data is queried later.

boto3 is imported lazily so the rest of the package works without it.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional


class AwsStore:
    def __init__(self, bucket: str, table: str, region: str = "eu-central-1", session=None):
        import boto3  # noqa: WPS433  (optional dependency)

        s = session or boto3.session.Session(region_name=region)
        self.bucket, self.table_name = bucket, table
        self.s3 = s.client("s3")
        self.table = s.resource("dynamodb").Table(table)
        self._errors = self.table.meta.client.exceptions

    # -- S3 -----------------------------------------------------------------
    def _put(self, key: str, body: str, content_type: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=body.encode("utf-8"),
                           ContentType=content_type, ServerSideEncryption="AES256")

    def put_raw(self, entity, run_id, page, records):
        self._put(f"raw/{entity}/dt={run_id[:10]}/{run_id}-p{page:04d}.json",
                  json.dumps(records, ensure_ascii=False), "application/json")

    def reject(self, entity, run_id, key, raw, problems):
        safe = (key or "nokey").replace("/", "_")
        self._put(f"rejected/{entity}/dt={run_id[:10]}/{run_id}-{safe}.json",
                  json.dumps({"key": key, "problems": problems, "raw": raw}, ensure_ascii=False), "application/json")

    # -- DynamoDB -----------------------------------------------------------
    def upsert(self, entity, key, record, stamp: datetime) -> bool:
        item = {"pk": f"{entity}#{key}", "entity": entity, "stamp": stamp.isoformat(),
                "record": json.dumps(record, ensure_ascii=False)}
        try:
            self.table.put_item(Item=item,
                                ConditionExpression="attribute_not_exists(pk) OR #s < :s",
                                ExpressionAttributeNames={"#s": "stamp"},
                                ExpressionAttributeValues={":s": item["stamp"]})
            return True
        except self._errors.ConditionalCheckFailedException:
            return False

    def get(self, entity, key) -> Optional[dict]:
        item = self.table.get_item(Key={"pk": f"{entity}#{key}"}).get("Item")
        return json.loads(item["record"]) if item else None

    def get_checkpoint(self, entity):
        item = self.table.get_item(Key={"pk": f"checkpoint#{entity}"}).get("Item")
        return datetime.fromisoformat(item["watermark"]) if item else None

    def set_checkpoint(self, entity, watermark):
        self.table.put_item(Item={"pk": f"checkpoint#{entity}", "watermark": watermark.isoformat()})
