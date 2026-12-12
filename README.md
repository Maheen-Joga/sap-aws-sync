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

The first entity is **business partners** (`API_BUSINESS_PARTNER`, entity set `A_BusinessPartner`),
which every S/4HANA system has and the SAP Business Accelerator Hub sandbox serves read-only.

## Try it

```bash
pip install -e ".[dev]"
pytest                    # 43 tests, no network, AWS mocked with moto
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
s4sync status --store ./data
```

## What it handles

| Problem in real integrations | How |
|---|---|
| Server-side paging, sometimes with relative next links | follows `__next` as given; absolute, root-relative and relative links resolved |
| Rate limits and flaky networks | 429/5xx/network errors retried with exponential backoff and `Retry-After`; other 4xx fail at once |
| Delta loads on a date-only field | read from the watermark's day minus one day; already-stored versions skipped |
| New records with no change date | filter is `LastChangeDate ge X or CreationDate ge X` |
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
| `s4sync/simulate.py` | a simulated SAP service (paging, filters, failures, changes) for tests and the demo |

## Status

The sync, the local store and the AWS store are done and tested. Next: the Lambda function,
infrastructure as code (Terraform) and a deployment from GitHub Actions without stored AWS keys,
then sales orders as a second entity.

## License

MIT
