from conftest import load_function

plan = load_function("plan_enrolment")


def meeting(start, end, day="MONDAY"):
    return [{"day": day, "start": start, "end": end}]


def course(course_id, timetable, credits=3, section="01", checks=(), line=1):
    return {"lineNo": line, "courseId": course_id, "sectionId": section, "credits": credits,
            "timetable": timetable, "checks": list(checks)}


def enrolment(course_id, timetable, registration="REG-OLD", section="01"):
    return {"courseId": course_id, "sectionId": section, "timetable": timetable, "registrationId": registration}


def reasons(courses, enrolments=(), used=0, limit=20):
    result = plan.make_plan("REG-NEW", courses, list(enrolments), used, limit)
    return [d["reasons"] for d in result["decisions"]], result


def test_back_to_back_courses_do_not_conflict():
    got, _ = reasons([course("A", meeting("09:00", "10:00")), course("B", meeting("10:00", "11:00"))])
    assert got == [[], []]


def test_same_time_on_another_day_does_not_conflict():
    got, _ = reasons([course("A", meeting("09:00", "10:00")), course("B", meeting("09:00", "10:00", "FRIDAY"))])
    assert got == [[], []]


def test_first_of_two_conflicting_courses_wins():
    got, _ = reasons([course("A", meeting("09:00", "11:00")), course("B", meeting("10:00", "12:00"))])
    assert got == [[], ["TIMETABLE_CONFLICT"]]


def test_rejected_course_blocks_neither_time_nor_credits():
    failed = [{"passed": False, "reason": "SECTION_FULL"}]
    got, result = reasons([course("A", meeting("09:00", "11:00"), checks=failed), course("B", meeting("09:00", "11:00"))])
    assert got == [["SECTION_FULL"], []] and result["totalCredits"] == 3


def test_credit_limit_is_inclusive_and_later_smaller_course_may_fit():
    courses = [course("A", meeting("09:00", "10:00"), 4), course("B", meeting("10:00", "11:00"), 4),
               course("C", meeting("11:00", "12:00"), 2)]
    got, result = reasons(courses, used=2, limit=8)
    assert got == [[], ["CREDIT_LIMIT_EXCEEDED"], []] and result["totalCredits"] == 8


def test_second_section_of_the_same_course_is_rejected():
    got, _ = reasons([course("A", meeting("09:00", "10:00")), course("A", meeting("13:00", "14:00"), section="02")])
    assert got == [[], ["DUPLICATE_COURSE_IN_REQUEST"]]


def test_existing_enrolment():
    taken = meeting("09:00", "11:00")
    got, _ = reasons([course("A", taken), course("B", taken)], [enrolment("A", taken)])
    assert got == [["ALREADY_ENROLLED"], ["TIMETABLE_CONFLICT"]]


def test_own_enrolment_of_an_earlier_attempt_stays_approved_and_is_not_counted_again():
    full = [{"passed": False, "reason": "SECTION_FULL"}]  # this request took the last seat
    slot = meeting("09:00", "11:00")
    got, result = reasons([course("A", slot, checks=full)], [enrolment("A", slot, "REG-NEW")], used=3)
    assert got == [[]] and result["selected"] == [] and result["totalCredits"] == 3
