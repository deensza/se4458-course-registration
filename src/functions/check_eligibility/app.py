"""CheckEligibility: is the student known and allowed to register?"""
from regcommon.data import get_item
from regcommon.runtime import operation


@operation("CheckEligibility")
def handler(event, _context):
    student = get_item("STUDENTS", studentId=event["studentId"])
    if student is None:
        reason = "STUDENT_NOT_FOUND"
    elif student.get("eligibilityStatus") != "ELIGIBLE":
        reason = "STUDENT_NOT_ELIGIBLE"
    else:
        reason = None
    return {"passed": reason is None, "reason": reason}
