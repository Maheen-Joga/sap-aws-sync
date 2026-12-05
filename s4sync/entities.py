"""Which SAP entity sets are synced, and how to read their keys and change stamps.

Business partners are the first entity: every S/4HANA system has them and the
SAP sandbox serves them read-only. ``A_BusinessPartner`` stamps changes with a
date (``LastChangeDate``, Edm.DateTime) and a separate time
(``LastChangeTime``, Edm.Time); a partner never changed after creation has no
change date, so ``CreationDate`` is the fallback.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from .odata import parse_date, parse_time


@dataclass(frozen=True)
class Entity:
    name: str                  # short name used in storage paths and reports
    service: str               # OData service name
    entity_set: str
    key: str
    change_date: str           # Edm.DateTime field used in the $filter
    change_time: Optional[str]  # Edm.Time field, if the date has no time part
    created: str
    fields: tuple[str, ...]

    def stamp(self, rec: dict) -> Optional[datetime]:
        """When this record last changed (UTC), or None if the record carries no date at all."""
        d = parse_date(rec.get(self.change_date)) or parse_date(rec.get(self.created))
        if d is None:
            return None
        if self.change_time and rec.get(self.change_date):
            t = parse_time(rec.get(self.change_time))
            if t is not None:
                d = d.replace(hour=0, minute=0, second=0, microsecond=0) + t
        return d.astimezone(timezone.utc)


BUSINESS_PARTNER = Entity(
    name="business_partner",
    service="API_BUSINESS_PARTNER",
    entity_set="A_BusinessPartner",
    key="BusinessPartner",
    change_date="LastChangeDate",
    change_time="LastChangeTime",
    created="CreationDate",
    fields=("BusinessPartner", "BusinessPartnerCategory", "BusinessPartnerFullName", "BusinessPartnerGrouping",
            "BusinessPartnerIsBlocked", "CreationDate", "LastChangeDate", "LastChangeTime"),
)

ENTITIES = {e.name: e for e in (BUSINESS_PARTNER,)}

SANDBOX_ROOT = "https://sandbox.api.sap.com/s4hanacloud/sap/opu/odata/sap"


def service_url(entity: Entity, root: str = SANDBOX_ROOT) -> str:
    return f"{root.rstrip('/')}/{entity.service}"


def overlap_start(watermark: Optional[datetime], overlap: timedelta) -> Optional[datetime]:
    """Where the next delta read starts. The filter field is a date, so the read
    always goes back to the start of the watermark's day minus the overlap;
    records already stored are skipped by version, not by the filter."""
    if watermark is None:
        return None
    start = watermark - overlap
    return start.replace(hour=0, minute=0, second=0, microsecond=0)
