"""CommitEnrolment: save all selected courses in one DynamoDB transaction.

The transaction succeeds completely or changes nothing. Its conditions, not the
earlier checks, guarantee that a section is never overbooked, that a student
never exceeds the credit limit and that nothing is deducted twice.
"""
import os

from regcommon.data import (
    dynamodb,
    enrolment_key,
    get_item,
    item_key,
    now_iso,
    section_key,
)
from regcommon.errors import (
    EnrolmentConflictError,
    PermanentServiceError,
    TransientServiceError,
)
from regcommon.runtime import operation

BUSY_CODES = {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded"}


def table_name(name):
    return os.environ[f"{name}_TABLE"]


def build_transaction(event, now):
    student_id, semester = event["studentId"], event["semester"]
    registration_id, version = event["registrationId"], event["termLoadVersion"]
    actions = [
        {
            "Update": {  # only the execution that owns the request may commit
                "TableName": table_name("REQUESTS"),
                "Key": {"registrationId": registration_id},
                "UpdateExpression": "SET enrolmentCommitted = :true",
                "ConditionExpression": "processingStatus = :processing AND executionId = :execution",
                "ExpressionAttributeValues": {
                    ":true": True,
                    ":processing": "PROCESSING",
                    ":execution": event["executionId"],
                },
            }
        },
        {
            "Update": {  # optimistic lock on the student's credits and timetable
                "TableName": table_name("TERM_LOADS"),
                "Key": {"studentId": student_id, "semester": semester},
                "UpdateExpression": "SET registeredCredits = :credits, version = :next, updatedAt = :now",
                "ConditionExpression": (
                    "version = :current" if version else "attribute_not_exists(studentId)"
                ),
                "ExpressionAttributeValues": {
                    ":credits": event["totalCredits"],
                    ":next": version + 1,
                    ":now": now,
                    **({":current": version} if version else {}),
                },
            }
        },
    ]
    for course in event["selected"]:
        course_id, section_id = course["courseId"], course["sectionId"]
        actions += [
            {
                "Update": {
                    "TableName": table_name("SECTIONS"),
                    "Key": {
                        "courseId": course_id,
                        "semesterSection": section_key(semester, section_id),
                    },
                    "UpdateExpression": "SET enrolledCount = enrolledCount + :one",
                    "ConditionExpression": "enrolledCount < maxCapacity",
                    "ExpressionAttributeValues": {":one": 1},
                }
            },
            {
                "Put": {
                    "TableName": table_name("ENROLMENTS"),
                    "Item": {
                        "studentId": student_id,
                        "semesterCourse": enrolment_key(semester, course_id),
                        "semester": semester,
                        "courseId": course_id,
                        "sectionId": section_id,
                        "credits": course["credits"],
                        "timetable": course["timetable"],
                        "registrationId": registration_id,
                        "enrolledAt": now,
                    },
                    "ConditionExpression": "attribute_not_exists(studentId)",
                }
            },
            {
                "Put": {
                    "TableName": table_name("ITEMS"),
                    "Item": {
                        "registrationId": registration_id,
                        "itemKey": item_key(course["lineNo"], course_id, section_id),
                        "courseId": course_id,
                        "sectionId": section_id,
                        "registrationStatus": "APPROVED",
                        "processedAt": now,
                    },
                }
            },
        ]
    return actions


def already_committed(event):
    """True if an earlier attempt saved everything but its response was lost."""
    for course in event["selected"]:
        saved = get_item(
            "ENROLMENTS",
            studentId=event["studentId"],
            semesterCourse=enrolment_key(event["semester"], course["courseId"]),
        )
        if (
            saved is None
            or saved["registrationId"] != event["registrationId"]
            or saved["sectionId"] != course["sectionId"]
        ):
            return False
    return True


@operation("CommitEnrolment")
def handler(event, _context):
    client = dynamodb().meta.client
    try:
        client.transact_write_items(TransactItems=build_transaction(event, now_iso()))
    except client.exceptions.TransactionCanceledException as error:
        codes = [r.get("Code", "None") for r in error.response.get("CancellationReasons", [])]
        if "ConditionalCheckFailed" in codes:
            if already_committed(event):
                return {"committed": True, "replayed": True}
            if codes[0] == "ConditionalCheckFailed":
                raise PermanentServiceError("this execution no longer owns the request") from error
            raise EnrolmentConflictError(
                "a section or the student's enrolments changed since the plan was made"
            ) from error
        if BUSY_CODES & set(codes):
            raise TransientServiceError(f"transaction cancelled: {codes}") from error
        raise
    return {"committed": True, "replayed": False}
