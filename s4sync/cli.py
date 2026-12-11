"""s4sync command line.

    s4sync demo                      full sync, changes, delta sync, a failure: all on the simulated service
    s4sync sync --store ./data       sync from the SAP sandbox into local JSON (needs SAP_API_KEY)
    s4sync status --store ./data     records, checkpoint and rejects in a local store

The SAP API key is read from the SAP_API_KEY environment variable, never from
the command line, so it does not end up in shell history.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from . import __version__
from .entities import ENTITIES, SANDBOX_ROOT, service_url
from .odata import ODataClient, ODataError
from .simulate import SimulatedService, make_partners
from .store import LocalStore
from .sync import Report, sync


def _print_report(r: Report, title: str) -> None:
    print(f"{title}")
    print(f"  mode       {r.mode}" + (f" (since {r.since[:10]})" if r.since else ""))
    print(f"  pages      {r.pages}   retries {r.retries}")
    print(f"  fetched    {r.fetched}")
    print(f"  written    {r.written}")
    print(f"  unchanged  {r.unchanged}   (already stored, skipped by version)")
    print(f"  rejected   {r.rejected}" + "".join(f"\n               {n} × {p}" for p, n in r.problems.items()))
    print(f"  watermark  {r.watermark_before or '-'}  ->  {r.watermark_after or '-'}\n")


def cmd_demo(args) -> int:
    from datetime import datetime, timezone
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    now = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
    svc = SimulatedService(make_partners(args.n, t0, seed=args.seed), page_size=50)
    svc.records["1000007"]["BusinessPartnerFullName"] = ""          # one bad record at the source
    root = Path(args.store) if args.store else Path(tempfile.mkdtemp(prefix="s4sync-demo-"))
    store = LocalStore(root)

    def client():
        return ODataClient(svc.service_url, transport=svc, sleep=lambda s: None)

    print(f"Simulated SAP service with {args.n} business partners (invented data), 50 per page\n")
    _print_report(sync(client(), ENTITIES["business_partner"], store, now=now), "1. First run (full load)")

    later = now + timedelta(days=1)
    svc.change("1000003", later, BusinessPartnerFullName="Spreewerk Maschinenbau SE")
    svc.change("1000011", later + timedelta(hours=2), BusinessPartnerIsBlocked=True)
    svc.fail_next(429)
    _print_report(sync(client(), ENTITIES["business_partner"], store, now=later + timedelta(hours=3)),
                  "2. Next day: 2 partners changed, SAP rate-limits once (delta load)")

    _print_report(sync(client(), ENTITIES["business_partner"], store, now=later + timedelta(hours=4)),
                  "3. Same run again (nothing new is written)")

    svc.fail_next(503, 503, 503, 503, 503)
    try:
        sync(ODataClient(svc.service_url, transport=svc, sleep=lambda s: None, max_retries=2),
             ENTITIES["business_partner"], store, now=later + timedelta(hours=5))
    except ODataError as e:
        print(f"4. SAP down: run failed after retries ({e.status} {e.message}); watermark not moved\n")
    print(f"Store: {root}  ({len(store.records('business_partner'))} records)")
    return 0


def cmd_sync(args) -> int:
    key = os.environ.get("SAP_API_KEY")
    if not key and args.root == SANDBOX_ROOT:
        print("Set SAP_API_KEY to your SAP Business Accelerator Hub API key (api.sap.com).", file=sys.stderr)
        return 2
    entity = ENTITIES[args.entity]
    client = ODataClient(service_url(entity, args.root), api_key=key)
    try:
        r = sync(client, entity, LocalStore(args.store), full=args.full)
    except ODataError as e:
        print(f"sync failed: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(r.to_dict(), indent=2))
    else:
        _print_report(r, f"Synced {entity.entity_set}")
    return 0


def cmd_status(args) -> int:
    store = LocalStore(args.store)
    for name in ENTITIES:
        recs = store.records(name)
        rej = sum(len(p.read_text(encoding="utf-8").splitlines())
                  for p in (Path(args.store) / "rejected" / name).glob("*.jsonl"))
        wm = store.get_checkpoint(name)
        print(f"{name}: {len(recs)} records, {rej} rejected, watermark {wm.isoformat() if wm else '-'}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="s4sync", description="Sync SAP S/4HANA data (OData V2) into local files or AWS.")
    p.add_argument("--version", action="version", version=f"s4sync {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="run the whole flow on the simulated SAP service")
    d.add_argument("--n", type=int, default=120)
    d.add_argument("--seed", type=int, default=7)
    d.add_argument("--store", help="where to write (default: a temporary folder)")
    s = sub.add_parser("sync", help="sync from SAP into a local store")
    s.add_argument("--store", default="./data")
    s.add_argument("--entity", choices=sorted(ENTITIES), default="business_partner")
    s.add_argument("--root", default=SANDBOX_ROOT, help="OData root (default: the SAP sandbox)")
    s.add_argument("--full", action="store_true", help="ignore the checkpoint and read everything")
    s.add_argument("--json", action="store_true")
    st = sub.add_parser("status", help="summarise a local store")
    st.add_argument("--store", default="./data")
    a = p.parse_args(argv)
    return {"demo": cmd_demo, "sync": cmd_sync, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
