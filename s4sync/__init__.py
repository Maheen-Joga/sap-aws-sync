"""s4sync: sync SAP S/4HANA data over OData V2 into local files or AWS (S3 + DynamoDB)."""

from .odata import ODataClient, ODataError

__all__ = ["ODataClient", "ODataError"]
__version__ = "0.1.0"
