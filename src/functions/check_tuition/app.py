"""CheckTuition: does the student have outstanding tuition payments?"""
from regcommon.data import get_item
from regcommon.runtime import operation


@operation("CheckTuition")
def handler(event, _context):
    student = get_item("STUDENTS", studentId=event["studentId"])
    # A missing student is reported once, by CheckEligibility.
    # Any status other than PAID blocks the registration (fail closed).
    passed = student is None or student.get("tuitionStatus") == "PAID"
    return {"passed": passed, "reason": None if passed else "TUITION_OUTSTANDING"}
