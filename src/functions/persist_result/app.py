"""PersistResult: store the decision per course and the final request status."""
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError
from regcommon.data import item_key, now_iso, table
from regcommon.errors import PermanentServiceError
from regcommon.runtime import operation


def request_level_rejection(event, reasons):
    """Every course is rejected for the same reasons (invalid file, tuition, ...)."""
    return [
        {**course, "status": "REJECTED", "reasons": reasons, "detail": event["detail"]}
        for course in event["courses"]
    ]


def overall_status(decisions):
    approved = sum(d["status"] == "APPROVED" for d in decisions)
    if approved == 0:
        return "REJECTED"
    return "APPROVED" if approved == len(decisions) else "PARTIALLY_APPROVED"


@operation("PersistResult")
def handler(event, _context):
    registration_id, now = event["registrationId"], now_iso()
    # Checks that passed contribute a null reason.
    reasons = [r for r in event["reasons"] if r]
    decisions = event["decisions"]
    if decisions is None:
        decisions = request_level_rejection(event, reasons)
    status = overall_status(decisions)

    with table("ITEMS").batch_writer() as batch:
        for d in decisions:
            item = {
                "registrationId": registration_id,
                "itemKey": item_key(d["lineNo"], d["courseId"], d["sectionId"]),
                "courseId": d["courseId"],
                "sectionId": d["sectionId"],
                "registrationStatus": d["status"],
                "processedAt": now,
            }
            if d["reasons"]:
                item["rejectionReason"] = d["reasons"][0]
                item["rejectionReasons"] = d["reasons"]
            if d.get("detail"):
                item["rejectionDetail"] = d["detail"]
            batch.put_item(Item=item)

    try:
        table("REQUESTS").update_item(
            Key={"registrationId": registration_id},
            UpdateExpression=(
                "SET processingStatus = :status, processedAt = :now, rejectionReasons = :reasons, "
                "rejectionDetail = :detail, notificationStatus = :pending"
            ),
            ConditionExpression=Attr("executionId").eq(event["executionId"]),
            ExpressionAttributeValues={
                ":status": status,
                ":now": now,
                ":reasons": reasons,
                ":detail": event["detail"],
                ":pending": "PENDING",
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise PermanentServiceError("this execution no longer owns the request") from error
        raise
    return {
        "status": status,
        "processedAt": now,
        "decisions": decisions,
        "reasons": reasons,
    }
