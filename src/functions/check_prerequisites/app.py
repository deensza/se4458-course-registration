"""CheckPrerequisites: compare one course with the student's academic history."""
from boto3.dynamodb.conditions import Key
from regcommon.data import query_all
from regcommon.runtime import operation


@operation("CheckPrerequisites")
def handler(event, _context):
    course_id = event["courseId"]
    history = query_all(
        "ACADEMIC_HISTORY",
        KeyConditionExpression=Key("studentId").eq(event["studentId"]),
        ConsistentRead=True,
    )
    completed = {h["courseId"] for h in history if h["completionStatus"] == "COMPLETED"}
    if course_id in completed:
        return {"passed": False, "reason": "COURSE_ALREADY_COMPLETED", "missing": []}

    prerequisites = query_all(
        "PREREQUISITES",
        KeyConditionExpression=Key("courseId").eq(course_id),
        ConsistentRead=True,
    )
    missing = sorted({p["prerequisiteCourseId"] for p in prerequisites} - completed)
    return {
        "passed": not missing,
        "reason": "PREREQUISITE_NOT_SATISFIED" if missing else None,
        "missing": missing,
    }
