"""Claiming and committing against in-memory DynamoDB tables."""
import pytest
from conftest import load_function
from regcommon.errors import EnrolmentConflictError, PermanentServiceError

claim, plan, check = (load_function(n) for n in ("claim_request", "plan_enrolment", "check_section"))
commit, persist, fail = (load_function(n) for n in ("commit_enrolment", "persist_result", "record_failure"))


def do_claim(registration, execution, student="STU-101", content="h"):
    return claim.handler({"registrationId": registration, "studentId": student, "semester": "2026-FALL",
                          "payloadHash": content, "sourceKey": "incoming/x.json", "executionId": execution}, None)


def make_plan(registration, student, *courses):
    evaluated = []
    for line, (course_id, section_id) in enumerate(courses, 1):
        checked = check.handler({"courseId": course_id, "sectionId": section_id, "semester": "2026-FALL"}, None)
        evaluated.append({"lineNo": line, "courseId": course_id, "sectionId": section_id,
                          "credits": checked["credits"], "timetable": checked["timetable"], "checks": [checked]})
    decided = plan.handler({"registrationId": registration, "studentId": student, "semester": "2026-FALL",
                            "courses": evaluated}, None)
    return {**decided, "registrationId": registration, "studentId": student, "semester": "2026-FALL",
            "executionId": f"exec-{registration}"}


def seats(db, course_id, section_id="01"):
    return db.Table("SectionsTable").get_item(
        Key={"courseId": course_id, "semesterSection": f"2026-FALL#{section_id}"})["Item"]["enrolledCount"]


def credits(db, student):
    key = {"studentId": student, "semester": "2026-FALL"}
    return db.Table("TermLoadsTable").get_item(Key=key).get("Item", {}).get("registeredCredits", 0)


def test_commit_and_replay_deduct_once(aws):
    do_claim("REG-A", "exec-REG-A")
    planned = make_plan("REG-A", "STU-101", ("SE4458", "01"), ("SE4402", "01"))
    assert commit.handler(planned, None) == {"committed": True, "replayed": False}
    assert commit.handler(planned, None) == {"committed": True, "replayed": True}
    assert (seats(aws, "SE4458"), seats(aws, "SE4402"), credits(aws, "STU-101")) == (1, 1, 7)


def test_last_seat_goes_to_one_student_and_the_loser_changes_nothing(aws):
    for registration, student in (("REG-A", "STU-113"), ("REG-B", "STU-114")):
        do_claim(registration, f"exec-{registration}", student)
    first = make_plan("REG-A", "STU-113", ("SE4480", "01"))
    second = make_plan("REG-B", "STU-114", ("ELEC1001", "01"), ("SE4480", "01"))
    commit.handler(first, None)
    with pytest.raises(EnrolmentConflictError):
        commit.handler(second, None)
    assert (seats(aws, "SE4480"), seats(aws, "ELEC1001"), credits(aws, "STU-114")) == (1, 0, 0)
    again = make_plan("REG-B", "STU-114", ("ELEC1001", "01"), ("SE4480", "01"))
    assert [d["status"] for d in again["decisions"]] == ["APPROVED", "REJECTED"]


def test_two_requests_of_one_student_cannot_exceed_the_limit(aws):
    for registration in ("REG-A", "REG-B"):
        do_claim(registration, f"exec-{registration}", "STU-115")
    first = make_plan("REG-A", "STU-115", ("SE4458", "02"), ("ELEC1001", "01"))
    second = make_plan("REG-B", "STU-115", ("SE3355", "02"), ("SE4402", "01"))
    commit.handler(first, None)
    with pytest.raises(EnrolmentConflictError):
        commit.handler(second, None)
    assert credits(aws, "STU-115") == 6
    assert make_plan("REG-B", "STU-115", ("SE3355", "02"))["decisions"][0]["reasons"] == ["CREDIT_LIMIT_EXCEEDED"]


def test_duplicate_claims(aws):
    assert not do_claim("REG-A", "one")["duplicate"]
    assert not do_claim("REG-A", "one")["duplicate"]  # retry of the same step
    assert do_claim("REG-A", "two")["duplicate"]
    assert do_claim("REG-A", "two", content="other")["contentDiffers"]


def test_failed_request_can_be_claimed_again_only_with_the_same_content(aws):
    do_claim("REG-A", "one")
    error = {"Error": "PermanentServiceError", "Cause": '{"errorMessage": "[CheckSection] down"}'}
    failed = fail.handler({"ownedRegistrationId": "REG-A", "executionId": "one", "sourceKey": "k", "error": error}, None)
    assert failed["failedOperation"] == "CheckSection" and failed["recorded"]
    assert do_claim("REG-A", "two", content="other")["duplicate"]
    assert not do_claim("REG-A", "two")["duplicate"]


def test_failure_before_the_claim_is_recorded_without_touching_the_original(aws):
    do_claim("REG-A", "one")
    error = {"Error": "PermanentServiceError", "Cause": '{"errorMessage": "[LoadRequest] gone"}'}
    result = fail.handler({"ownedRegistrationId": None, "executionId": "two", "sourceKey": "k", "error": error}, None)
    assert result["registrationId"].startswith("FAILED-")
    assert aws.Table("RequestsTable").get_item(Key={"registrationId": "REG-A"})["Item"]["processingStatus"] == "PROCESSING"


def test_resume_after_commit_then_failure(aws):
    do_claim("REG-A", "exec-REG-A")
    commit.handler(make_plan("REG-A", "STU-101", ("SE4480", "01")), None)
    fail.handler({"ownedRegistrationId": "REG-A", "executionId": "exec-REG-A", "sourceKey": "k",
                  "error": {"Error": "X", "Cause": "[PersistResult] down"}}, None)
    assert do_claim("REG-A", "retry")["resume"]
    resumed = make_plan("REG-A", "STU-101", ("SE4480", "01"))
    assert resumed["decisions"][0]["status"] == "APPROVED" and not resumed["hasSelection"]
    assert seats(aws, "SE4480") == 1


def test_execution_without_ownership_cannot_commit_or_persist(aws):
    do_claim("REG-A", "somebody-else")
    planned = make_plan("REG-A", "STU-101", ("SE4458", "01"))
    with pytest.raises(PermanentServiceError):
        commit.handler(planned, None)
    with pytest.raises(PermanentServiceError):
        persist.handler({**planned, "courses": []}, None)
    assert seats(aws, "SE4458") == 0
