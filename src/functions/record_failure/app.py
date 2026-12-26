"""RecordFailure: store which operation failed when a request cannot be completed.

No course is approved here. If the enrolments were already saved, the record
keeps enrolmentCommitted=true, and uploading the same request again finishes it.
"""
import hashlib
import json
import os
import re

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError
from regcommon.data import now_iso, table
from regcommon.runtime import log, operation


def describe(error):
    """Turn the Step Functions error output into (operation, reason)."""
    cause = error.get("Cause", "")
    try:
        message = json.loads(cause).get("errorMessage", cause)
    except (ValueError, AttributeError):
        message = cause
    found = re.match(r"\[(\w+)\]", message)
    failed_operation = found.group(1) if found else "UNKNOWN"
    return failed_operation, f"{error.get('Error', 'UnknownError')}: {message}"[:1000]


def failure_values(failed_operation, reason):
    return {
        ":failed": "FAILED",
        ":now": now_iso(),
        ":operation": failed_operation,
        ":reason": reason,
    }


FAILURE_FIELDS = (
    "SET processingStatus = :failed, processedAt = :now, "
    "failedOperation = :operation, failureReason = :reason"
)


def record_owned(registration_id, execution_id, values):
    try:
        table("REQUESTS").update_item(
            Key={"registrationId": registration_id},
            UpdateExpression=FAILURE_FIELDS,
            ConditionExpression=Attr("executionId").eq(execution_id),
            ExpressionAttributeValues=values,
        )
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def record_unclaimed(event, values):
    """The request failed before it was claimed, so its own ID must not be touched."""
    registration_id = "FAILED-" + hashlib.sha256(event["executionId"].encode()).hexdigest()[:16]
    table("REQUESTS").update_item(
        Key={"registrationId": registration_id},
        UpdateExpression=FAILURE_FIELDS
        + ", studentId = :unknown, semester = :unknown, reportSemester = :open, "
        "executionId = :execution, sourceKey = :source",
        ExpressionAttributeValues={
            **values,
            ":unknown": "UNKNOWN",
            ":open": os.environ["OPEN_SEMESTER"],
            ":execution": event["executionId"],
            ":source": event["sourceKey"],
        },
    )
    return registration_id


@operation("RecordFailure")
def handler(event, _context):
    failed_operation, reason = describe(event["error"])
    registration_id = event["ownedRegistrationId"]
    values = failure_values(failed_operation, reason)
    if registration_id:
        recorded = record_owned(registration_id, event["executionId"], values)
    else:
        registration_id, recorded = record_unclaimed(event, values), True
    log("ERROR", "registration failed", registrationId=registration_id,
        failedOperation=failed_operation, reason=reason, sourceKey=event["sourceKey"])
    return {
        "registrationId": registration_id,
        "failedOperation": failed_operation,
        "reason": reason,
        "recorded": recorded,
    }
