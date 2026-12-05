"""s4sync: sync SAP S/4HANA data over OData V2 into local files or AWS (S3 + DynamoDB)."""

from .entities import BUSINESS_PARTNER, ENTITIES, Entity
from .odata import ODataClient, ODataError
from .store import LocalStore
from .sync import Report, sync

__all__ = ["BUSINESS_PARTNER", "ENTITIES", "Entity", "LocalStore", "ODataClient", "ODataError", "Report", "sync"]
__version__ = "0.1.0"
