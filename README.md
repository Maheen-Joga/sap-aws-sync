# sap-aws-sync

Sync SAP S/4HANA master data into AWS the way production integrations have to: server-side paging,
retries with backoff, delta loads with a watermark, data-quality checks with a reject list, and
idempotent writes to S3 and DynamoDB. Python, standard library at its core, tested without
network access.

```mermaid
flowchart LR
    SAP["SAP S/4HANA<br/>OData V2 API"] -->|"pages, delta filter,<br/>retries"| SYNC["s4sync"]
    SYNC -->|every page as received| RAW["S3 raw/dt=…"]
    SYNC -->|"valid, newer version only<br/>(conditional write)"| DDB["DynamoDB<br/>current records"]
    SYNC -->|invalid, with reasons| REJ["S3 rejected/"]
    SYNC -->|after success only| CP["checkpoint<br/>(watermark)"]
```

Two entities so far, both served read-only by the SAP Business Accelerator Hub sandbox:

| Entity | Service | Entity set | Change stamp |
|---|---|---|---|
| `business_partner` | `API_BUSINESS_PARTNER` | `A_BusinessPartner` | `LastChangeDate` + `LastChangeTime`, else `CreationDate` |
| `sales_order` | `API_SALES_ORDER_SRV` | `A_SalesOrder` | `LastChangeDateTime` (exact), else `CreationDate` |

## Try it

```bash
pip install -e ".[dev]"
pytest                    # 54 tests, no network, AWS mocked with moto
s4sync demo               # full load, changes, delta load, rate limit, outage
```

Output of `s4sync demo`, shortened (copied from a real run; the data is generated, every name is invented):

```
1. First run (full load)
  pages      3   retries 0
  fetched    120
  written    119
  rejected   1
               1 × missing BusinessPartnerFullName

2. Next day: 2 partners changed, SAP rate-limits once (delta load)
  mode       delta (since 2026-11-16)
  pages      1   retries 1
  fetched    3
  written    2
  unchanged  1   (already stored, skipped by version)

3. Same run again (nothing new is written)
  written    0
  unchanged  2

4. SAP down: run failed after retries (503 simulated HTTP 503); watermark not moved
```

Against the SAP sandbox (needs a free API key from api.sap.com):

```bash
export SAP_API_KEY=...        # read from the environment, never a command-line argument
s4sync sync --store ./data
s4sync sync --store ./data --entity sales_order
s4sync status --store ./data
```

## What it handles

| Problem in real integrations | How |
|---|---|
| Server-side paging, sometimes with relative next links | follows `__next` as given; absolute, root-relative and relative links resolved |
| Rate limits and flaky networks | 429/5xx/network errors retried with exponential backoff and `Retry-After`; other 4xx fail at once |
| Delta loads on a date-only field | read from the watermark's day minus one day; already-stored versions skipped |
| New records with no change date | filter is `LastChangeDate ge X or CreationDate ge X` |
| Two changes on the same day | an exact `LastChangeDateTime`, where the entity has one, decides which version is newer |
| One entity's API fails | the other entities still sync; the run fails at the end so the alarm fires |
| Re-runs, overlaps, two runs at once | DynamoDB conditional write: only a newer change stamp wins |
| Failure half-way | watermark moves only after the whole run succeeded |
| Bad source data | rejected with reasons, counted in the run report, never silently dropped |
| Audit and re-processing | every raw page archived to `raw/<entity>/dt=YYYY-MM-DD/` |

The reasoning behind each point is in [docs/DECISIONS.md](docs/DECISIONS.md).

## Layout

| Module | |
|---|---|
| `s4sync/odata.py` | OData V2 client: paging, retries, SAP error bodies, `/Date(…)/` and `PT…` values |
| `s4sync/entities.py` | which entity sets are synced, their keys and change stamps |
| `s4sync/quality.py` | raw record → clean record, or reject with reasons |
| `s4sync/sync.py` | one run: delta window, pages, checks, writes, watermark |
| `s4sync/store.py` | store interface and a local JSON store |
| `s4sync/aws.py` | the same interface on S3 + DynamoDB |
| `s4sync/handler.py` | the AWS Lambda entry point |
| `infra/` | Terraform: bucket, table, function, schedule, alarm |
| `s4sync/simulate.py` | a simulated SAP service (paging, filters, failures, changes) for tests and the demo |

## Running on AWS

Every push to `main` runs the tests and then deploys with Terraform
([`.github/workflows/deploy.yml`](.github/workflows/deploy.yml)):

| Piece | What it is |
|---|---|
| `s4sync-sync` | Lambda function (Python 3.12) running one sync, every 6 hours via EventBridge Scheduler |
| `s4sync-data-<account>` | S3 bucket for raw pages and rejects; encrypted, public access blocked, raw pages expire after 90 days |
| `s4sync-records` | DynamoDB table for current records and checkpoints (on-demand) |
| `/s4sync/sap_api_key` | the SAP API key, an encrypted SSM parameter only the function can read |
| `s4sync-sync-errors` | CloudWatch alarm when a run fails |

GitHub gets short-lived AWS credentials through OIDC: no AWS keys are stored anywhere. The deploy
role only trusts this repository's `main` branch and may only manage resources named `s4sync-*`.
[`deploy/bootstrap.sh`](deploy/bootstrap.sh) creates it once, in AWS CloudShell.

The scheduled run syncs business partners. To add sales orders, set the Terraform variable
`entities = "business_partner,sales_order"`; each entity keeps its own checkpoint.

It runs on the AWS free plan; at four runs a day it stays far inside the free usage of Lambda,
S3, DynamoDB and CloudWatch.

## Next

A small status page with the latest run of each entity, and a data-quality report per run.

## License

MIT
