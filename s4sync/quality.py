"""Turn raw SAP records into clean records, or reject them with reasons.

A rejected record is never silently dropped: it goes to the rejected store with
the list of problems, so someone can fix it at the source.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from .entities import Entity
from .odata import parse_date

CATEGORY = {"1": "person", "2": "organization", "3": "group"}


@dataclass
class Checked:
    key: Optional[str]
    record: Optional[dict]        # clean record, None if rejected
    problems: list[str] = field(default_factory=list)
    stamp: Optional[datetime] = None

    @property
    def ok(self) -> bool:
        return self.record is not None


def check_business_partner(raw: dict, entity: Entity, now: datetime) -> Checked:
    problems = []
    key = str(raw.get(entity.key) or "").strip() or None
    if not key:
        problems.append("missing key BusinessPartner")
    name = (raw.get("BusinessPartnerFullName") or "").strip()
    if not name:
        problems.append("missing BusinessPartnerFullName")
    cat = str(raw.get("BusinessPartnerCategory") or "")
    if cat not in CATEGORY:
        problems.append(f"unknown BusinessPartnerCategory {cat!r}")
    try:
        stamp = entity.stamp(raw)
        created = parse_date(raw.get(entity.created))
    except ValueError as e:
        problems.append(str(e))
        stamp = created = None
    if stamp is None and not any("OData V2" in p for p in problems):
        problems.append("no CreationDate or LastChangeDate")
    if stamp and stamp > now + timedelta(days=1):
        problems.append(f"change date {stamp.date()} is in the future")
    if stamp and created and created.date() > stamp.date():
        problems.append("created after last change")
    if problems:
        return Checked(key, None, problems, stamp)
    return Checked(key, {
        "id": key,
        "name": name,
        "category": CATEGORY[cat],
        "grouping": raw.get("BusinessPartnerGrouping") or None,
        "blocked": bool(raw.get("BusinessPartnerIsBlocked")),
        "created": created.date().isoformat() if created else None,
        "changed": stamp.isoformat(),
    }, [], stamp)


def _amount(value) -> Optional[float]:
    """OData V2 sends Edm.Decimal as a string ("1250.50")."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def check_sales_order(raw: dict, entity: Entity, now: datetime) -> Checked:
    problems = []
    key = str(raw.get(entity.key) or "").strip() or None
    if not key:
        problems.append("missing key SalesOrder")
    customer = str(raw.get("SoldToParty") or "").strip()
    if not customer:
        problems.append("missing SoldToParty")
    amount = _amount(raw.get("TotalNetAmount"))
    if amount is None:
        problems.append(f"TotalNetAmount not a number: {raw.get('TotalNetAmount')!r}")
    elif amount < 0:
        problems.append("negative TotalNetAmount")
    currency = str(raw.get("TransactionCurrency") or "")
    if len(currency) != 3 or not currency.isalpha():
        problems.append(f"bad TransactionCurrency {currency!r}")
    try:
        stamp = entity.stamp(raw)
        created = parse_date(raw.get(entity.created))
    except ValueError as e:
        problems.append(str(e))
        stamp = created = None
    if stamp is None and not any("OData V2" in p for p in problems):
        problems.append("no CreationDate or LastChangeDate")
    if stamp and stamp > now + timedelta(days=1):
        problems.append(f"change date {stamp.date()} is in the future")
    if problems:
        return Checked(key, None, problems, stamp)
    return Checked(key, {
        "id": key,
        "type": raw.get("SalesOrderType") or None,
        "sales_org": raw.get("SalesOrganization") or None,
        "customer": customer,
        "net_amount": round(amount, 2),
        "currency": currency.upper(),
        "status": raw.get("OverallSDProcessStatus") or None,
        "created": created.date().isoformat() if created else None,
        "changed": stamp.isoformat(),
    }, [], stamp)


CHECKS = {"business_partner": check_business_partner, "sales_order": check_sales_order}


def check(raw: dict, entity: Entity, now: datetime) -> Checked:
    return CHECKS[entity.name](raw, entity, now)
