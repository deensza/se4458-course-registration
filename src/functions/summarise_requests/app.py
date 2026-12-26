"""SummariseRequests: count the registration requests of the reporting period."""
from collections import Counter
from datetime import datetime, timedelta

from boto3.dynamodb.conditions import Key
from regcommon.data import plain, query_all
from regcommon.runtime import operation

ISO = "%Y-%m-%dT%H:%M:%SZ"
DECIDED = ("APPROVED", "PARTIALLY_APPROVED", "REJECTED")


def reporting_period(scheduled_time, lookback_minutes):
    """lookbackMinutes = 0 means: everything since registration opened."""
    end = datetime.strptime(scheduled_time, ISO)
    start = end - timedelta(minutes=lookback_minutes) if lookback_minutes else None
    return (start.strftime(ISO) if start else None), end.strftime(ISO)


@operation("SummariseRequests")
def handler(event, _context):
    start, end = reporting_period(event["scheduledTime"], int(event["lookbackMinutes"]))
    period = Key("processedAt").between(start, end) if start else Key("processedAt").lte(end)
    # Requests still in progress have no processedAt, so the index omits them.
    requests = query_all(
        "REQUESTS",
        IndexName="semester-processedAt-index",
        KeyConditionExpression=Key("reportSemester").eq(event["semester"]) & period,
    )
    counts = Counter(r["processingStatus"] for r in requests)
    return plain(
        {
            "periodStart": start,
            "periodEnd": end,
            "totalProcessedRequests": sum(counts[s] for s in DECIDED),
            "fullyApprovedRequests": counts["APPROVED"],
            "partiallyApprovedRequests": counts["PARTIALLY_APPROVED"],
            "rejectedRequests": counts["REJECTED"],
            "technicallyFailedRequests": counts["FAILED"],
            "ignoredDuplicateUploads": sum(r.get("duplicateAttempts", 0) for r in requests),
        }
    )
