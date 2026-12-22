# Design decisions

Short records of why the sync works the way it does. Each one names the failure it prevents.

## 1. Pull with delta reads, not events

S/4HANA can send business events, but many real landscapes, and the public SAP sandbox, only offer
the OData APIs. A scheduled pull works everywhere and is easy to replay. The cost is latency
(minutes, not seconds), which is fine for master data such as business partners.
[sap-event-bridge](https://github.com/Maheen-Joga/sap-event-bridge) covers the event-driven side.

## 2. The delta filter reads whole days, plus one day of overlap

`LastChangeDate` is an `Edm.DateTime` holding a date; the time is a separate `LastChangeTime`
field that cannot be combined into one filter condition. So the filter starts at midnight of the
watermark's day minus one day, and records already stored are skipped by their version. Reading a
few records twice is cheap; missing one is not.

## 3. The filter also checks `CreationDate`

A business partner that was created and never changed has no `LastChangeDate`. A filter on the
change date alone never returns it, so new partners would silently never arrive. The filter is
`LastChangeDate ge X or CreationDate ge X`. A test covers exactly this case.

## 4. Writes are conditional on the change stamp

Every record is stored with its change stamp, and a write only succeeds if the stored stamp is
older (`attribute_not_exists(pk) OR stamp < :s` in DynamoDB, one atomic request). Re-runs,
overlapping reads, retried pages and two runs at once therefore cannot duplicate data or move a
record backwards in time.

## 5. The watermark moves only after the whole run succeeded

If SAP fails on page 7 of 10, pages 1-6 are already stored, but the checkpoint stays where it was.
The next run reads the same window again and decision 4 makes that harmless. A watermark moved
too early would lose the records on pages 7-10 for good.

## 6. Next links are opaque, and may be relative

The client follows `__next` exactly as given and never builds `$skiptoken` itself. Some SAP
services return the link relative to the service, which is a known source of paging failures in
integration tools, so absolute, root-relative and relative links are all resolved.

## 7. Retries only where a retry can help

429, 408 and 5xx responses and network errors are retried with exponential backoff, honouring
`Retry-After`. Other 4xx errors (bad filter, wrong key) are returned at once, because repeating
them only burns rate limit.

## 8. Bad records are kept, not dropped

A record without a name, with an unknown category or with impossible dates goes to `rejected/`
with the list of problems, and the run report counts them by problem. Silent drops make data
quietly wrong; a reject list can be fixed at the source.

## 9. Raw pages are archived before anything else

Every page is written to `raw/<entity>/dt=YYYY-MM-DD/` exactly as received. That gives an audit
trail, allows re-processing after a bug fix without calling SAP again, and is already partitioned
the way Athena expects.

## 10. The API key comes from the environment

`SAP_API_KEY` is read from the environment, so it never appears in shell history, and the AWS
deployment will read it from SSM Parameter Store, encrypted.

## 11. One delta filter form for every entity

Sales orders carry an exact `LastChangeDateTime` (Edm.DateTimeOffset) next to the date-only
`LastChangeDate`. The filter still uses the date with one day of overlap, the same form as business
partners, so the delta logic stays in one place; the exact timestamp only decides which version is
newer. Two changes to the same order on the same day are therefore ordered correctly, which a
date-only stamp could not do.

## 12. One failing entity does not stop the others

The scheduled run syncs each configured entity on its own. If sales orders fail, business partners
are still synced and checkpointed, and the run raises at the end so the alarm still fires. Which
entities run is a Terraform variable (`entities`), so turning one on is a one-line change, not a
code change.
