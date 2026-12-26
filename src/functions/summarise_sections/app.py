"""SummariseSections: enrolment, remaining seats and occupancy per section."""
import os

from boto3.dynamodb.conditions import Key
from regcommon.data import dynamodb, plain, query_all
from regcommon.errors import TransientServiceError
from regcommon.runtime import operation

BATCH = 100  # DynamoDB limit for BatchGetItem
MAX_ROUNDS = 5


def read_sections(keys):
    """Read the current counters from the table itself (strongly consistent)."""
    name, sections = os.environ["SECTIONS_TABLE"], []
    for start in range(0, len(keys), BATCH):
        pending = {name: {"Keys": keys[start : start + BATCH], "ConsistentRead": True}}
        for _ in range(MAX_ROUNDS):
            page = dynamodb().batch_get_item(RequestItems=pending)
            sections += page["Responses"].get(name, [])
            pending = page.get("UnprocessedKeys")
            if not pending:
                break
        else:
            raise TransientServiceError("DynamoDB left section keys unprocessed")
    return sections


def summarise(section):
    capacity, enrolled = int(section["maxCapacity"]), int(section["enrolledCount"])
    return {
        "courseId": section["courseId"],
        "sectionId": section["sectionId"],
        "maxCapacity": capacity,
        "enrolledStudents": enrolled,
        "remainingCapacity": capacity - enrolled,
        "occupancyPercentage": round(100 * enrolled / capacity, 2) if capacity else 100.0,
    }


@operation("SummariseSections")
def handler(event, _context):
    index = query_all(
        "SECTIONS",
        IndexName="semester-index",
        KeyConditionExpression=Key("semester").eq(event["semester"]),
    )
    keys = [{k: i[k] for k in ("courseId", "semesterSection")} for i in index]
    rows = sorted(
        (summarise(s) for s in read_sections(keys)),
        key=lambda r: (r["courseId"], r["sectionId"]),
    )
    return plain(
        {
            "sections": rows,
            "fullSections": [
                {"courseId": r["courseId"], "sectionId": r["sectionId"]}
                for r in rows
                if r["remainingCapacity"] <= 0
            ],
        }
    )
