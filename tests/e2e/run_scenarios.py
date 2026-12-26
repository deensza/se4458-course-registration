#!/usr/bin/env python3
"""Run test scenarios T1-T13 against a deployed stack and document the results.

    python database/seed.py --reset
    python tests/e2e/run_scenarios.py --environment aws

Each registration file is uploaded to S3 and nothing else is triggered by hand:
EventBridge has to start the workflow. The script then compares the execution
and the database with the expected result and writes docs/test-results/.
"""
import argparse
import json
import pathlib
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "database"))
from seed import stack_outputs  # noqa: E402

SEMESTER = "2026-FALL"
A, R, P = "APPROVED", "REJECTED", "PARTIALLY_APPROVED"


def plain(value):
    return json.loads(json.dumps(value, default=lambda v: int(v) if v == int(v) else float(v)))


class System:
    def __init__(self, stack, environment):
        self.out, self.environment = stack_outputs(stack), environment
        self.run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        self.s3, self.sfn = boto3.client("s3"), boto3.client("stepfunctions")
        self.db = boto3.resource("dynamodb")

    def table(self, name):
        return self.db.Table(self.out[f"{name}TableName"])

    def get(self, name, **key):
        return plain(self.table(name).get_item(Key=key, ConsistentRead=True).get("Item"))

    def upload(self, sample):
        key = f"incoming/{self.run_id}/{sample}.json"
        body = (ROOT / "samples" / f"{sample}.json").read_bytes()
        self.s3.put_object(Bucket=self.out["RegistrationsBucketName"], Key=key, Body=body)
        return key

    def find_execution(self, key, timeout=90):
        """The execution EventBridge started for this object."""
        seen, deadline = set(), time.time() + timeout
        while time.time() < deadline:
            page = self.sfn.list_executions(
                stateMachineArn=self.out["RegistrationWorkflowArn"], maxResults=100
            )
            for item in page["executions"]:
                arn = item["executionArn"]
                if arn in seen:
                    continue
                seen.add(arn)
                source = json.loads(self.sfn.describe_execution(executionArn=arn)["input"])
                if source["detail"]["object"]["key"] == key:
                    return arn
            time.sleep(1)
        raise TimeoutError(f"EventBridge started no execution for {key}")

    def wait(self, arn, timeout=180):
        deadline = time.time() + timeout
        while time.time() < deadline:
            execution = self.sfn.describe_execution(executionArn=arn)
            if execution["status"] != "RUNNING":
                return execution
            time.sleep(1)
        raise TimeoutError(arn)

    def history(self, arn):
        pages = self.sfn.get_paginator("get_execution_history").paginate(executionArn=arn)
        return [event for page in pages for event in page["events"]]

    def process(self, sample):
        """Upload one sample, wait for its execution and collect what happened."""
        key = self.upload(sample)
        arn = self.find_execution(key)
        execution, events = self.wait(arn), self.history(arn)
        entered = [e["stateEnteredEventDetails"]["name"] for e in events if "stateEnteredEventDetails" in e]
        errors = [e["taskFailedEventDetails"]["error"] for e in events if "taskFailedEventDetails" in e]
        return {
            "sample": f"samples/{sample}.json",
            "execution": arn.rsplit(":", 1)[-1],
            "executionStatus": execution["status"],
            "finalState": entered[-1] if entered else None,
            "transitions": len(entered),
            "taskErrors": errors,
            "states": entered,
        }

    def request(self, registration_id):
        return self.get("Requests", registrationId=registration_id) or {}

    def items(self, registration_id):
        rows = self.table("Items").query(
            KeyConditionExpression=Key("registrationId").eq(registration_id), ConsistentRead=True
        )["Items"]
        return {f"{r['courseId']}/{r['sectionId']}": r.get("rejectionReason", r["registrationStatus"]) for r in rows}

    def enrolments(self, student_id):
        rows = self.table("Enrolments").query(
            KeyConditionExpression=Key("studentId").eq(student_id), ConsistentRead=True
        )["Items"]
        return sorted(f"{r['courseId']}/{r['sectionId']}" for r in rows)

    def credits(self, student_id):
        return (self.get("TermLoads", studentId=student_id, semester=SEMESTER) or {}).get("registeredCredits", 0)

    def enrolled(self, course_id, section_id):
        return self.get("Sections", courseId=course_id, semesterSection=f"{SEMESTER}#{section_id}")["enrolledCount"]


RESULTS = []


def record(test, scenario, expected, actual, run, passed):
    RESULTS.append(
        {"test": test, "scenario": scenario, "expected": expected, "actual": actual, "passed": bool(passed), "runs": run}
    )
    print(f"{'PASS' if passed else 'FAIL'}  {test:5} {scenario}: {actual}", flush=True)


def simple(system, test, scenario, sample, registration_id, status, items, student=None, enrolled=(), reason=None):
    """Run one file and compare request status, item results and enrolments."""
    run = system.process(sample)
    request, actual_items = system.request(registration_id), system.items(registration_id)
    actual_enrolled = system.enrolments(student) if student else []
    passed = (
        run["executionStatus"] == "SUCCEEDED"
        and request.get("processingStatus") == status
        and actual_items == items
        and actual_enrolled == sorted(enrolled)
        and (reason is None or request.get("rejectionReasons") == [reason])
        and request.get("notificationStatus") == "SENT"
    )
    expected = f"{status}" + (f" ({reason})" if reason else "") + f"; items {items}; enrolled {sorted(enrolled)}"
    actual = (
        f"{request.get('processingStatus')} {request.get('rejectionReasons') or ''}; items {actual_items}; "
        f"enrolled {actual_enrolled}"
    )
    record(test, scenario, expected, actual, [run], passed)


def t01(s):
    items = {"SE4458/01": A, "SE3355/02": A, "SE4402/01": A}
    simple(s, "T1", "Valid registration request", "T01-valid", "REG-1001", A, items, "STU-101", items)


def t02(s):
    simple(s, "T2a", "Inactive student", "T02a-inactive-student", "REG-1002", R,
           {"SE4458/01": "STUDENT_NOT_ELIGIBLE"}, "STU-102", reason="STUDENT_NOT_ELIGIBLE")


def t02b(s):
    simple(s, "T2b", "Unknown student", "T02b-unknown-student", "REG-1003", R,
           {"SE4458/01": "STUDENT_NOT_FOUND"}, "STU-999", reason="STUDENT_NOT_FOUND")


def t02c(s):
    simple(s, "T2c", "Request without courses", "T02c-missing-fields", "REG-1004", R, {}, reason="INVALID_REQUEST")


def t02d(s):
    run = s.process("T02d-not-json")
    rows = s.table("Requests").scan(ConsistentRead=True)["Items"]
    row = next((r for r in rows if r["sourceKey"].endswith(f"{s.run_id}/T02d-not-json.json")), {})
    actual = f"{row.get('registrationId')}: {row.get('processingStatus')} {row.get('rejectionReasons')}"
    record("T2d", "File that is not JSON", "REJECTED (INVALID_REQUEST) under a generated ID", actual, [run],
           run["executionStatus"] == "SUCCEEDED" and row.get("processingStatus") == R
           and row.get("rejectionReasons") == ["INVALID_REQUEST"])


def t03(s):
    simple(s, "T3", "Outstanding tuition payments", "T03-outstanding-tuition", "REG-1006", R,
           {"SE4458/01": "TUITION_OUTSTANDING"}, "STU-103", reason="TUITION_OUTSTANDING")


def t04(s):
    simple(s, "T4", "Course prerequisite not satisfied", "T04-missing-prerequisite", "REG-1007", P,
           {"SE4470/01": "PREREQUISITE_NOT_SATISFIED", "ELEC1001/01": A}, "STU-104", ["ELEC1001/01"])


def t05(s):
    simple(s, "T5", "Section with no available capacity", "T05-section-full", "REG-1008", P,
           {"SE4490/01": "SECTION_FULL", "ELEC1001/01": A}, "STU-105", ["ELEC1001/01"])


def t06(s):
    simple(s, "T6", "Registration containing multiple courses", "T06-multiple-courses", "REG-1009", P,
           {"SE4458/02": A, "SE4490/01": "SECTION_FULL", "SE4470/01": "PREREQUISITE_NOT_SATISFIED",
            "SE4402/01": A, "SE3355/02": A}, "STU-106", ["SE4458/02", "SE4402/01", "SE3355/02"])


def t07(s):
    simple(s, "T7a", "Timetable conflict within one request", "T07a-conflict-within-request", "REG-1010", P,
           {"SE4458/01": A, "SE3380/01": "TIMETABLE_CONFLICT"}, "STU-107", ["SE4458/01"])
    simple(s, "T7b", "Timetable conflict with an existing enrolment", "T07b-conflict-with-enrolment", "REG-1011", R,
           {"SE3355/01": "TIMETABLE_CONFLICT"}, "STU-107", ["SE4458/01"])


def t08(s):
    simple(s, "T8", "Maximum credit limit exceeded", "T08-credit-limit", "REG-1012", P,
           {"SE4910/01": A, "SE4458/02": A, "SE3355/02": "CREDIT_LIMIT_EXCEEDED"}, "STU-108",
           ["SE4910/01", "SE4458/02"])


def t09(s):
    run = s.process("T09-temporary-failure")
    status, enrolled = s.request("REG-1013").get("processingStatus"), s.enrolments("STU-109")
    record("T9", "Temporary service failure", "CheckTuition fails twice, is retried and the request is APPROVED",
           f"task errors {run['taskErrors']}; {status}; enrolled {enrolled}", [run],
           run["taskErrors"] == ["TransientServiceError"] * 2 and status == A and enrolled == ["SE4458/02"])


def t10(s):
    run = s.process("T10a-permanent-failure")
    request, enrolled = s.request("REG-1014"), s.enrolments("STU-110")
    record("T10a", "Permanent service failure",
           "Execution FAILED; request stored as FAILED at CheckSection; nothing enrolled",
           f"execution {run['executionStatus']}; {request.get('processingStatus')} at {request.get('failedOperation')}; "
           f"enrolled {enrolled}", [run],
           run["executionStatus"] == "FAILED" and request.get("processingStatus") == "FAILED"
           and request.get("failedOperation") == "CheckSection" and enrolled == [])
    simple(s, "T10b", "Same request uploaded again after the failure", "T10b-resubmit-after-failure", "REG-1014", A,
           {"SE4402/01": A}, "STU-110", ["SE4402/01"])


def t10c(s):
    run = s.process("T10c-notification-failure")
    request, enrolled = s.request("REG-1015"), s.enrolments("STU-111")
    record("T10c", "Notification failure", "Registration stays APPROVED; notification FAILED; one commit only",
           f"{request.get('processingStatus')}; notification {request.get('notificationStatus')}; enrolled {enrolled}; "
           f"commits {run['states'].count('CommitEnrolment')}", [run],
           run["executionStatus"] == "SUCCEEDED" and request.get("processingStatus") == A
           and request.get("notificationStatus") == "FAILED" and enrolled == ["SE4402/01"]
           and run["states"].count("CommitEnrolment") == 1)


def snapshot(s, student, sections):
    return {"credits": s.credits(student), **{f"{c}/{n}": s.enrolled(c, n) for c, n in sections}}


def t11(s):
    sections = [("SE4458", "01"), ("SE3355", "02"), ("SE4402", "01")]
    before = snapshot(s, "STU-101", sections)
    run = s.process("T11a-same-registration-id")
    after, attempts = snapshot(s, "STU-101", sections), s.request("REG-1001").get("duplicateAttempts")
    record("T11a", "Duplicate registration request (same ID)", f"Ends in DuplicateIgnored; counters stay {before}",
           f"{run['finalState']}; counters {after}; duplicateAttempts {attempts}", [run],
           run["finalState"] == "DuplicateIgnored" and before == after and attempts == 1)
    run = s.process("T11b-new-id-same-courses")
    after, items = snapshot(s, "STU-101", sections), s.items("REG-1016")
    record("T11b", "Same courses under a new registration ID", f"ALREADY_ENROLLED; counters stay {before}",
           f"{s.request('REG-1016').get('processingStatus')}; items {items}; counters {after}", [run],
           before == after and set(items.values()) == {"ALREADY_ENROLLED"})


def t12(s):
    sections = [("SE4458", "01"), ("ELEC1001", "01")]
    before = snapshot(s, "STU-112", sections)
    run = s.process("T12-counters")
    after = snapshot(s, "STU-112", sections)
    expected = {k: v + (6 if k == "credits" else 1) for k, v in before.items()}
    record("T12", "Enrolment and capacity updated", f"{before} -> {expected}", f"{before} -> {after}", [run], after == expected)


def race(s, samples):
    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(s.process, samples))


def x1(s):
    runs = race(s, ["X1a-last-seat", "X1b-last-seat"])
    results = [s.items(r).get("SE4480/01") for r in ("REG-1018", "REG-1019")]
    count = s.enrolled("SE4480", "01")
    record("X1", "Two students request the last seat at the same time", "One APPROVED, one SECTION_FULL, 1 of 1 seats used",
           f"{sorted(results)}; seats used {count}", runs, sorted(results) == [A, "SECTION_FULL"] and count == 1)


def x2(s):
    runs = race(s, ["X2a-credit-race", "X2b-credit-race"])
    credits, enrolled = s.credits("STU-115"), s.enrolments("STU-115")
    values = {"SE4458/02": 4, "ELEC1001/01": 2, "SE3355/02": 3, "SE4402/01": 3}
    record("X2", "Two simultaneous requests of one student exceed the credit limit (8)",
           "Total stays at or below 8 credits and equals the sum of the enrolments",
           f"{credits} credits; enrolled {enrolled}", runs,
           0 < credits <= 8 and credits == sum(values[e] for e in enrolled))


def x3(s):
    bucket, body = s.out["RegistrationsBucketName"], (ROOT / "samples" / "T01-valid.json").read_bytes()
    keys = [f"incoming/{s.run_id}/notes.txt", f"archive/{s.run_id}/T01-valid.json"]
    for key in keys:
        s.s3.put_object(Bucket=bucket, Key=key, Body=body)
    started = []
    for key in keys:
        try:
            started.append(s.find_execution(key, timeout=10))
        except TimeoutError:
            pass
    record("X3", "Uploads that do not match incoming/*.json", "No workflow execution is started",
           f"{len(started)} executions started for {len(keys)} uploads", [], not started)


def t13(s):
    machine, started = s.out["ReportingWorkflowArn"], datetime.now(timezone.utc)
    if s.environment == "local":  # the emulator does not fire schedules
        arn = s.sfn.start_execution(stateMachineArn=machine, input=json.dumps(
            {"semester": SEMESTER, "lookbackMinutes": 0, "scheduledTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        ))["executionArn"]
        trigger = "started by the test script (the emulator does not fire schedules)"
    else:
        arn, deadline = None, time.time() + 400
        while arn is None and time.time() < deadline:
            page = s.sfn.list_executions(stateMachineArn=machine, maxResults=5)["executions"]
            arn = next((e["executionArn"] for e in page if e["startDate"] > started), None)
            time.sleep(0 if arn else 5)
        if arn is None:
            raise TimeoutError("EventBridge Scheduler started no reporting execution")
        trigger = "started by EventBridge Scheduler"
    execution = s.wait(arn)
    location = json.loads(execution["output"])
    report = json.loads(s.s3.get_object(Bucket=location["bucket"], Key=location["key"])["Body"].read())
    counts, sections = report["registrationRequests"], report["courseSections"]
    consistent = all(
        r["enrolledStudents"] == s.enrolled(r["courseId"], r["sectionId"])
        and r["remainingCapacity"] == r["maxCapacity"] - r["enrolledStudents"]
        and r["occupancyPercentage"] == round(100 * r["enrolledStudents"] / r["maxCapacity"], 2)
        for r in sections
    )
    rows = s.table("Requests").scan(ConsistentRead=True)["Items"]
    in_db = {x: sum(r["processingStatus"] == x for r in rows) for x in (A, P, R)}
    passed = (
        execution["status"] == "SUCCEEDED" and consistent and len(sections) == 11
        and counts["totalProcessedRequests"] == sum(in_db.values())
        and (counts["fullyApprovedRequests"], counts["partiallyApprovedRequests"], counts["rejectedRequests"])
        == (in_db[A], in_db[P], in_db[R])
        and {"courseId": "SE4490", "sectionId": "01"} in report["fullCourseSections"]
    )
    (ROOT / "docs" / "test-results").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "test-results" / f"{s.environment}-sample-report.json").write_text(json.dumps(report, indent=2) + "\n")
    record("T13", "Scheduled workflow execution", "Report stored in S3; every number agrees with the database",
           f"{trigger}; {location['key']}; {counts}; full {[f['courseId'] for f in report['fullCourseSections']]}",
           [{"execution": arn.rsplit(":", 1)[-1], "executionStatus": execution["status"]}], passed)


def guarded(test):
    def run(system):
        try:
            test(system)
        except Exception as error:  # a crash is a failed test, not a lost one
            record(test.__name__, "test aborted", "no exception", f"{type(error).__name__}: {error}", [], False)
    return run


def write_results(system):
    folder = ROOT / "docs" / "test-results"
    folder.mkdir(parents=True, exist_ok=True)
    RESULTS.sort(key=lambda r: (r["test"][0] == "X", int("".join(c for c in r["test"] if c.isdigit()) or 0), r["test"]))
    passed = sum(r["passed"] for r in RESULTS)
    where = {"aws": "AWS", "local": "a local AWS emulator (LocalStack), not AWS"}[system.environment]
    lines = [
        f"# Test results: {system.environment}", "",
        f"Run `{system.run_id}` (UTC) on {where}. **{passed} of {len(RESULTS)} passed.**", "",
        "Generated by `tests/e2e/run_scenarios.py`. X1-X3 are additional tests (concurrency and event filtering).", "",
        "| Test | Scenario | Input | Expected | Actual | Result |", "|---|---|---|---|---|---|",
    ]
    for r in RESULTS:
        inputs = "<br>".join(f"`{x['sample']}`" for x in r["runs"] if "sample" in x) or "-"
        lines.append(f"| {r['test']} | {r['scenario']} | {inputs} | {r['expected']} | {r['actual']} | {'PASS' if r['passed'] else '**FAIL**'} |")
    lines += ["", "## Executions", "", "| Test | Execution | Status | Final state | State transitions |", "|---|---|---|---|---|"]
    for r in RESULTS:
        for x in r["runs"]:
            lines.append(f"| {r['test']} | `{x['execution']}` | {x['executionStatus']} | {x.get('finalState', '-')} | {x.get('transitions', '-')} |")
    (folder / f"{system.environment}-results.md").write_text("\n".join(lines) + "\n")
    return passed == len(RESULTS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack", default="se4458-registration")
    parser.add_argument("--environment", choices=["aws", "local"], required=True)
    options = parser.parse_args()
    system = System(options.stack, options.environment)
    if system.request("REG-1001"):
        sys.exit("The tables contain earlier results. Run: python database/seed.py --reset")

    independent = [t01, t02, t02b, t02c, t02d, t03, t04, t05, t06, t07, t08, t10, t10c]
    # New AWS accounts start with a Lambda concurrency limit of only 10.
    with ThreadPoolExecutor(5 if options.environment == "local" else 2) as pool:
        list(pool.map(lambda test: guarded(test)(system), independent))
    for test in (t09, t11, t12, x1, x2, x3, t13):  # these compare counters, so nothing else may run
        guarded(test)(system)
    sys.exit(0 if write_results(system) else 1)


if __name__ == "__main__":
    main()
