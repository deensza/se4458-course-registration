"""PlanEnrolment: decide which of the requested courses can be taken together.

Timetable conflicts and the credit limit depend on the other courses, so this
runs once, after all per-course checks. Courses are considered in request order.
"""
from boto3.dynamodb.conditions import Key
from regcommon.data import get_item, plain, query_all
from regcommon.errors import PermanentServiceError
from regcommon.runtime import operation


def overlaps(first, second):
    """True if two timetables share time. Back-to-back meetings do not conflict."""
    return any(
        a["day"] == b["day"] and a["start"] < b["end"] and b["start"] < a["end"]
        for a in first
        for b in second
    )


def make_plan(registration_id, courses, enrolments, registered_credits, max_credits):
    enrolled = {e["courseId"]: e for e in enrolments}
    timetable = [(e["courseId"], e["timetable"]) for e in enrolments]
    credits = registered_credits
    selected, seen, decisions = [], set(), []

    for course in courses:
        course_id = course["courseId"]
        existing = enrolled.get(course_id)
        own = (
            existing is not None
            and existing["registrationId"] == registration_id
            and existing["sectionId"] == course["sectionId"]
            and course_id not in seen
        )
        reasons, detail = [], None

        if own:
            pass  # saved by an earlier attempt of this same request
        elif course_id in seen:
            reasons.append("DUPLICATE_COURSE_IN_REQUEST")
        elif existing is not None:
            reasons.append("ALREADY_ENROLLED")
        else:
            reasons += [c["reason"] for c in course["checks"] if not c["passed"]]
            missing = [m for c in course["checks"] for m in c.get("missing", [])]
            if missing:
                detail = "missing prerequisites: " + ", ".join(missing)
            if not reasons:
                clash = next((c for c, t in timetable if overlaps(t, course["timetable"])), None)
                if clash:
                    reasons.append("TIMETABLE_CONFLICT")
                    detail = f"overlaps with {clash}"
                elif credits + course["credits"] > max_credits:
                    reasons.append("CREDIT_LIMIT_EXCEEDED")
                    detail = f"{credits} + {course['credits']} credits is above the limit of {max_credits}"
                else:
                    credits += course["credits"]
                    timetable.append((course_id, course["timetable"]))
                    selected.append(
                        {k: course[k] for k in ("lineNo", "courseId", "sectionId", "credits", "timetable")}
                    )
        seen.add(course_id)
        decisions.append(
            {
                "lineNo": course["lineNo"],
                "courseId": course_id,
                "sectionId": course["sectionId"],
                "status": "REJECTED" if reasons else "APPROVED",
                "reasons": reasons,
                "detail": detail,
            }
        )
    return {"decisions": decisions, "selected": selected, "totalCredits": credits}


@operation("PlanEnrolment")
def handler(event, _context):
    student_id, semester = event["studentId"], event["semester"]
    student = get_item("STUDENTS", studentId=student_id)
    if student is None:
        raise PermanentServiceError(f"student {student_id} disappeared during processing")

    # Read the version BEFORE the enrolments. If another request changes them
    # after this point, the version check in CommitEnrolment fails.
    load = get_item("TERM_LOADS", studentId=student_id, semester=semester) or {}
    enrolments = query_all(
        "ENROLMENTS",
        KeyConditionExpression=Key("studentId").eq(student_id)
        & Key("semesterCourse").begins_with(f"{semester}#"),
        ConsistentRead=True,
    )
    plan = make_plan(
        event["registrationId"],
        event["courses"],
        plain(enrolments),
        int(load.get("registeredCredits", 0)),
        int(student["maxCredits"]),
    )
    plan["reasons"], plan["detail"] = [], None  # nothing applies to the whole request
    plan["hasSelection"] = bool(plan["selected"])
    plan["termLoadVersion"] = int(load.get("version", 0))
    return plan
