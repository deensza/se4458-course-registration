"""ClaimRequest: make sure each registrationId is processed only once.

A conditional write creates the registration request record. Whoever creates it
owns the request; every other upload with the same registrationId is a duplicate.
A request may be claimed again only if it has the same content and its previous
attempt ended in FAILED or was abandoned (lease expired).
"""
import os
import time

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError
from regcommon.data import get_item, now_iso, table
from regcommon.runtime import operation

# Longer than the TimeoutSeconds of the workflow, so a live owner is never evicted.
LEASE_SECONDS = 900


def try_claim(event, now):
    same_content = Attr("payloadHash").eq(event["payloadHash"])
    abandoned = Attr("processingStatus").eq("PROCESSING") & Attr("leaseExpiresAt").lt(now)
    claimable = (
        Attr("registrationId").not_exists()
        | Attr("executionId").eq(event["executionId"])  # retry of this very step
        | (same_content & (Attr("processingStatus").eq("FAILED") | abandoned))
    )
    try:
        return table("REQUESTS").update_item(
            Key={"registrationId": event["registrationId"]},
            UpdateExpression=(
                "SET studentId = :student, semester = :semester, reportSemester = :open, "
                "processingStatus = :processing, executionId = :execution, "
                "payloadHash = :hash, sourceKey = :source, leaseExpiresAt = :lease, "
                "receivedAt = if_not_exists(receivedAt, :received), "
                "duplicateAttempts = if_not_exists(duplicateAttempts, :zero) "
                "REMOVE processedAt, failedOperation, failureReason"
            ),
            ConditionExpression=claimable,
            ExpressionAttributeValues={
                ":student": event["studentId"],
                ":semester": event["semester"],
                ":open": os.environ["OPEN_SEMESTER"],
                ":processing": "PROCESSING",
                ":execution": event["executionId"],
                ":hash": event["payloadHash"],
                ":source": event["sourceKey"],
                ":lease": now + LEASE_SECONDS,
                ":received": now_iso(),
                ":zero": 0,
            },
            ReturnValues="ALL_NEW",
        )["Attributes"]
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return None
        raise


@operation("ClaimRequest")
def handler(event, _context):
    claimed = try_claim(event, int(time.time()))
    if claimed:
        return {
            "ownedRegistrationId": event["registrationId"],
            "duplicate": False,
            # True only when an earlier attempt failed after its enrolments were saved.
            "resume": bool(claimed.get("enrolmentCommitted", False)),
            "originalStatus": None,
            "contentDiffers": False,
        }

    table("REQUESTS").update_item(
        Key={"registrationId": event["registrationId"]},
        UpdateExpression="SET lastDuplicateAt = :now ADD duplicateAttempts :one",
        ExpressionAttributeValues={":now": now_iso(), ":one": 1},
    )
    original = get_item("REQUESTS", registrationId=event["registrationId"])
    return {
        "ownedRegistrationId": None,
        "duplicate": True,
        "resume": False,
        "originalStatus": original["processingStatus"],
        "contentDiffers": original["payloadHash"] != event["payloadHash"],
    }
