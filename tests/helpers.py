from datetime import datetime, timezone

from s4sync.odata import ODataClient
from s4sync.simulate import SimulatedService, make_partners

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def service(n=120, page_size=50, **kw):
    return SimulatedService(make_partners(n, T0), page_size=page_size, **kw)


def client(svc, **kw):
    kw.setdefault("sleep", lambda s: None)
    return ODataClient(svc.service_url, api_key="test-key", transport=svc, **kw)
