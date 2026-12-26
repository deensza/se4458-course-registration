"""CheckSection: does the section exist this semester and does it have a free seat?

This is an early check for a clear rejection reason. The binding capacity check
is the condition inside the CommitEnrolment transaction.
"""
from regcommon.data import get_item, plain, section_key
from regcommon.runtime import operation


@operation("CheckSection")
def handler(event, _context):
    course = get_item("COURSES", courseId=event["courseId"])
    section = get_item(
        "SECTIONS",
        courseId=event["courseId"],
        semesterSection=section_key(event["semester"], event["sectionId"]),
    )
    if course is None:
        return {"passed": False, "reason": "COURSE_NOT_FOUND", "credits": 0, "timetable": []}
    if section is None:
        return {"passed": False, "reason": "SECTION_NOT_FOUND", "credits": 0, "timetable": []}
    full = section["enrolledCount"] >= section["maxCapacity"]
    return plain(
        {
            "passed": not full,
            "reason": "SECTION_FULL" if full else None,
            "credits": course["credits"],
            "timetable": section["timetable"],
        }
    )
