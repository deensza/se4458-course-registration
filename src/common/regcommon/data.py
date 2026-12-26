"""DynamoDB / S3 access helpers. Table names come from environment variables."""
import os
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from botocore.config import Config

# Step Functions owns the long retries. The SDK only does short ones.
_CONFIG = Config(
    connect_timeout=2, read_timeout=5, retries={"mode": "standard", "total_max_attempts": 2}
)
_clients = {}


def _cached(name, factory):
    if name not in _clients:
        _clients[name] = factory()
    return _clients[name]


def dynamodb():
    return _cached("dynamodb", lambda: boto3.resource("dynamodb", config=_CONFIG))


def s3():
    return _cached("s3", lambda: boto3.client("s3", config=_CONFIG))


def table(logical_name):
    """table("STUDENTS") -> the table named in STUDENTS_TABLE."""
    return dynamodb().Table(os.environ[f"{logical_name}_TABLE"])


def get_item(logical_name, **key):
    """Strongly consistent read of one item. None when it does not exist."""
    return table(logical_name).get_item(Key=key, ConsistentRead=True).get("Item")


def query_all(logical_name, **kwargs):
    """Query and follow pagination until every page has been read."""
    items = []
    while True:
        page = table(logical_name).query(**kwargs)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def section_key(semester, section_id):
    return f"{semester}#{section_id}"


def enrolment_key(semester, course_id):
    return f"{semester}#{course_id}"


def item_key(line_no, course_id, section_id):
    return f"{int(line_no):02d}#{course_id}#{section_id}"


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def plain(value):
    """Convert DynamoDB Decimals so that a value can be serialised as JSON."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [plain(v) for v in value]
    return value
