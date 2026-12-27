# Serverless University Course Registration System

SE 4458 – Software for Large Scale Systems, Assignment 3 (Group B)
Bermal Deniz Akkaya

**Demonstration video:** [Watch on Google Drive](https://drive.google.com/file/d/18TRDYsWu0GFOB-Sg2N7983NRGcsijKze/view?usp=sharing) (7 minutes, with captions)

## Contents

1. [Application overview](#1-application-overview)
2. [System architecture](#2-system-architecture)
3. [Workflows](#3-workflows)
4. [Database design and selection](#4-database-design-and-selection)
5. [Business assumptions and design decisions](#5-business-assumptions-and-design-decisions)
6. [Deployment and configuration](#6-deployment-and-configuration)
7. [Tests and results](#7-tests-and-results)
8. [Monitoring](#8-monitoring)
9. [Architecture and scalability questions](#9-architecture-and-scalability-questions)
10. [Known limitations](#10-known-limitations)

## 1. Application overview

A student's registration request is a JSON file uploaded to Amazon S3. The upload starts a workflow
that checks the student and every requested course, enrols the student in the courses that pass,
stores the decision and generates a simulated notification. A second workflow runs on a schedule
and writes a summary of registrations and course occupancy to S3.

```json
{
  "registrationId": "REG-1001",
  "studentId": "STU-101",
  "semester": "2026-FALL",
  "courses": [
    { "courseId": "SE4458", "sectionId": "01" },
    { "courseId": "SE3355", "sectionId": "02" },
    { "courseId": "SE4402", "sectionId": "01" }
  ]
}
```

**Courses are approved or rejected independently.** A request can therefore end as `APPROVED`,
`PARTIALLY_APPROVED` or `REJECTED`. `FAILED` means a technical failure, not a decision.

| Path | Content |
|---|---|
| [`src/functions/`](src/functions) | 14 Lambda functions, one folder each |
| [`src/common/`](src/common/regcommon) | Shared helpers, copied into every package |
| [`statemachines/`](statemachines) | Both workflows in Amazon States Language (JSON) |
| [`infrastructure/template.yaml`](infrastructure/template.yaml) | CloudFormation/SAM template of all resources |
| [`infrastructure/eventbridge/`](infrastructure/eventbridge) | EventBridge rule and Scheduler configuration as JSON |
| [`database/`](database) | Data model, sample data and loading script |
| [`samples/`](samples) | Registration files used by the tests |
| [`tests/`](tests), [`docs/test-results/`](docs/test-results) | Unit tests, scenario runner and results |
| [`scripts/`](scripts) | Deploy, switch the schedule on or off, delete everything |

## 2. System architecture

![Architecture](docs/architecture.png)

1. A file is uploaded to `s3://<registrations bucket>/incoming/`. The bucket sends its events to EventBridge.
2. The EventBridge rule matches `Object Created` events of this bucket whose key matches `incoming/*.json`
   and starts the registration workflow. Events that cannot start it go to an SQS dead-letter queue.
3. Step Functions calls the Lambda functions, which read and write DynamoDB.
4. EventBridge Scheduler starts the reporting workflow, which stores a report in a **separate** bucket.
   That bucket sends no events, so a report can never start a registration.

| Function | Responsibility |
|---|---|
| LoadRequest | Read the file from S3 and validate its structure |
| ClaimRequest | Create the request record; detect duplicates |
| CheckEligibility | Student exists and is eligible |
| CheckTuition | No outstanding tuition |
| CheckPrerequisites | One course against the academic history |
| CheckSection | Section exists and has a free seat; read credits and timetable |
| PlanEnrolment | Timetable conflicts and credit limit across all courses |
| CommitEnrolment | Save enrolments, seats and credits in one transaction |
| PersistResult | Store the decision per course and the final status |
| SendNotification | Generate the simulated notification |
| RecordFailure | Store which operation failed |
| SummariseRequests | Report: count requests by status |
| SummariseSections | Report: enrolment and occupancy per section |
| StoreReport | Report: write the JSON file to S3 |

Each function has its own IAM role, limited to the tables and actions it uses.

## 3. Workflows

### Registration workflow

[`statemachines/registration.asl.json`](statemachines/registration.asl.json)

| Step | State type | What happens |
|---|---|---|
| InitialiseContext | Pass | Keep only the bucket and object from the event |
| LoadRequest, ClaimRequest | Task | Read, validate and claim the request |
| RouteClaimedRequest | Choice | Duplicate, invalid, resumed or new request |
| CheckStudent | Parallel | CheckEligibility and CheckTuition |
| IsStudentCleared | Choice | Reject the whole request or continue |
| RejectInvalidRequest, RejectStudent | Pass | Prepare the reasons for PersistResult |
| EvaluateCourses | Map | For each course, CheckPrerequisites and CheckSection in a nested Parallel |
| PlanEnrolment | Task | Select the courses that can be taken together |
| HasCoursesToEnrol | Choice | Skip the transaction if nothing is left |
| CommitEnrolment | Task | One DynamoDB transaction |
| CountConflict, CanReevaluate | Pass, Choice | Evaluate again if the data changed, at most 5 commit attempts |
| PersistResult, SendNotification | Task | Store the result, then notify |
| MarkNotificationFailed | Task (DynamoDB) | Store that only the notification failed |
| RouteOutcome | Choice | Select the end state |
| RegistrationApproved, RegistrationPartiallyApproved, RegistrationRejected, DuplicateIgnored | Succeed | Business outcomes |
| RecordFailure | Task | Store the failed operation |
| RegistrationFailed | Fail | Technical failure |

A rejected request ends in a **Succeed** state because the system worked correctly. Only technical
failures mark the execution as failed, so the failure metric and alarm are meaningful.

**Data between states.** The state input grows by named fields: `$.source`, `$.request`, `$.claim`,
`$.student`, `$.evaluatedCourses`, `$.decision`, `$.commit`, `$.result`. Each task receives only the
fields it needs (`Parameters`) and adds only named fields (`ResultSelector`, `ResultPath`).

**Retry.** Every Lambda task retries temporary errors (`TransientServiceError`, Lambda service errors,
timeouts) 3 times, and Lambda throttling 6 times, with exponential backoff and random jitter. The code
turns throttling, connection errors and 5xx responses of AWS services into `TransientServiceError`.

**Catch.**

- Any remaining error goes to RecordFailure, which stores `FAILED`, the failed operation and the reason.
  The execution then ends in RegistrationFailed.
- `EnrolmentConflictError` from CommitEnrolment means that another request changed the data after the
  plan was made. The workflow evaluates the courses again, with at most 5 commit attempts.
- An error in SendNotification only sets `notificationStatus = FAILED`. The registration stays completed.

### Reporting workflow

[`statemachines/reporting.asl.json`](statemachines/reporting.asl.json)

A Parallel state runs SummariseRequests and SummariseSections. StoreReport combines both results and
writes `reports/<semester>/<scheduled time>.json`. Tasks have the same Retry settings; Catch ends in
ReportFailed. Example: [aws-sample-report.json](docs/test-results/aws-sample-report.json).

## 4. Database design and selection

The system uses **Amazon DynamoDB**. The full data model is in [`database/README.md`](database/README.md).

Reasons for DynamoDB:

- Almost all access is by a known key: one student, one section, one request.
- Conditional writes and transactions provide exactly the guarantees needed: no overbooking and no
  double processing.
- It is used through HTTPS requests. Many concurrent Lambda functions do not exhaust a connection pool,
  as they could with RDS without RDS Proxy.
- On-demand tables need no capacity planning and cost almost nothing when idle.

RDS would make ad-hoc reports and joins easier. This system needs only two report queries, and both
are served by indexes.

**Stored or calculated?**

| Value | Approach | Reason |
|---|---|---|
| Enrolled students per section | Stored (`enrolledCount`) | A condition on one item (`enrolledCount < maxCapacity`) can protect the last seat. Counting enrolments first and writing later could not. |
| Available capacity | Calculated (`maxCapacity - enrolledCount`) | A second stored value could disagree with the first |
| Registered credits per student and semester | Stored (`TermLoads.registeredCredits`) | Changed in the same transaction as the enrolments and protected by `version` |

Stored values can only drift if someone edits the tables by hand, because the application changes them
only together with the enrolments.

## 5. Business assumptions and design decisions

Each entry gives the ambiguity, the decision, the reason, the implementation and the consequence.

### 5.1 What is a valid request?
- **Decision:** UTF-8 JSON up to 64 KB with a well-formed `registrationId`, `studentId` and `semester`, and 1–10 courses that each have `courseId` and `sectionId`. The semester must be the one open for registration.
- **Reason:** Malformed data should be stopped before any database check. Ten courses is more than a normal semester and keeps the transaction small.
- **Implementation:** `LoadRequest`; the open semester is the stack parameter `OpenSemester`. Invalid requests are stored as `REJECTED` with `INVALID_REQUEST`. A file without a usable ID gets a generated `INVALID-…` ID.
- **Consequence:** One syntax error in one course rejects the whole file. Only one semester can be open at a time.

### 5.2 Is a request one operation, or are courses independent?
- **Decision:** Courses are independent. Problems of the student (unknown, ineligible, unpaid tuition) reject everything. A course or section that does not exist rejects only that course (`COURSE_NOT_FOUND`, `SECTION_NOT_FOUND`).
- **Reason:** A student should not lose a seat in one course because another course is full.
- **Implementation:** The Map state evaluates each course; `PersistResult` derives the overall status. All approved courses are saved in one transaction.
- **Consequence:** A student may receive only part of the requested programme and must send a new request for alternatives.

### 5.3 Who is eligible?
- **Decision:** Only students with `eligibilityStatus = ELIGIBLE` and `tuitionStatus = PAID`. Any other or missing value blocks the registration.
- **Reason:** Rejecting on unknown values is safer than enrolling by mistake.
- **Implementation:** `CheckEligibility` and `CheckTuition`, in parallel. If both fail, both reasons are stored.
- **Consequence:** Instalment plans and exemptions are not modelled. The status is read once, at the start.

### 5.4 When is a prerequisite satisfied?
- **Decision:** The academic history must contain the prerequisite with `completionStatus = COMPLETED`. `FAILED` and `IN_PROGRESS` do not count, and neither does a course in the same request. All prerequisites are required.
- **Reason:** The result of an unfinished course is unknown.
- **Implementation:** `CheckPrerequisites`; missing courses are listed in `rejectionDetail`.
- **Consequence:** Alternatives ("A or B"), minimum grades and corequisites are not supported.

### 5.5 Can a completed course be taken again?
- **Decision:** No. A failed course can be repeated.
- **Reason:** Seats should go to students who still need the course.
- **Implementation:** `CheckPrerequisites` returns `COURSE_ALREADY_COMPLETED`.
- **Consequence:** Retaking a course to improve a grade is not possible.

### 5.6 Can a student take several sections of one course?
- **Decision:** No. The first section in the request is considered; later ones are rejected with `DUPLICATE_COURSE_IN_REQUEST`, even if the first is rejected. A course already taken this semester gives `ALREADY_ENROLLED`.
- **Reason:** Credits would be counted twice, and seats would be blocked.
- **Implementation:** `PlanEnrolment`; also guaranteed by the Enrolments key (student + semester + course).
- **Consequence:** A second section cannot be listed as a fallback, and changing sections is not supported.

### 5.7 What if two requested courses overlap?
- **Decision:** The course listed first wins. The later one gets `TIMETABLE_CONFLICT`. Existing enrolments always win. A course that starts exactly when another ends is not a conflict.
- **Reason:** Request order is a simple priority that the student controls.
- **Implementation:** `PlanEnrolment` compares days and times with existing enrolments and with the courses already selected.
- **Consequence:** The result depends on the order. The system does not search for the best combination.

### 5.8 What if the courses exceed the credit limit?
- **Decision:** Courses are added in request order while the total stays at or below `maxCredits`. A course that does not fit gets `CREDIT_LIMIT_EXCEEDED`; a later, smaller course may still fit.
- **Reason:** Same priority rule as above, and it uses the allowed credits well.
- **Implementation:** `PlanEnrolment`. Rejected courses use neither time nor credits.
- **Consequence:** The student does not necessarily get the maximum possible number of credits.

### 5.9 When is capacity updated?
- **Decision:** Only when the enrolment is saved, in the same transaction. Seats are not reserved during the checks.
- **Reason:** A reservation would need a timeout and a clean-up process.
- **Implementation:** `CommitEnrolment` increases `enrolledCount` with the condition `enrolledCount < maxCapacity`.
- **Consequence:** A course can pass the early check and still be full a moment later. The workflow then evaluates the request again.

### 5.10 How are duplicates identified?
- **Decision:** By `registrationId`. The first upload wins, and later uploads are ignored and counted, even with different content. A student who was rejected must use a new ID.
- **Reason:** EventBridge can deliver an event more than once, and users upload files twice. Both cases need the same protection.
- **Implementation:** Conditional write in `ClaimRequest`. The same course under a *new* ID is stopped by `ALREADY_ENROLLED`.
- **Exception:** The same content may be processed again if the first attempt ended in `FAILED` or was abandoned for 15 minutes. Enrolments that were already saved are recognised and not deducted again.
- **Consequence:** A corrected file with a used ID is ignored.

### 5.11 What if the notification fails?
- **Decision:** The registration stays valid. The notification is retried and then marked as `FAILED`.
- **Reason:** A message must not decide about a seat.
- **Implementation:** Separate Catch on `SendNotification`, after the result is stored.
- **Consequence:** Failed notifications are visible in the Requests table but are not sent again automatically.

### 5.12 What if several students want the same seat?
- **Decision:** The first successful transaction gets the seat. Upload order is not guaranteed.
- **Reason:** A strict queue would slow down all registrations.
- **Implementation:** Transaction condition, then re-evaluation for the others (test X1).
- **Consequence:** There is no waiting list.

### 5.13 What does the report cover?
- **Decision:** All requests of the open semester since registration opened, up to the scheduled time. `ReportLookbackMinutes` can limit it to recent minutes. Section numbers are always current totals.
- **Reason:** Occupancy is cumulative, so cumulative request counts fit it best.
- **Implementation:** Input of the EventBridge schedule; `SummariseRequests`. Invalid files count as rejected. `FAILED` requests and ignored duplicates are listed separately and are not in the total.
- **Consequence:** A request processed in the seconds between the scheduled time and the report can appear in the occupancy but only in the next request count.

### 5.14 What if there were no requests?
- **Decision:** The report is still written, with zero counts and `noRequestsInPeriod: true`.
- **Reason:** A missing report should always mean a problem.
- **Implementation:** `StoreReport`.
- **Consequence:** Quiet periods produce almost identical reports.

### 5.15 How are failures demonstrated?
- **Decision:** A request file may contain `testFault`, which makes one operation fail temporarily or permanently.
- **Reason:** Real AWS outages cannot be produced on demand. The simulated error passes through the real Retry and Catch settings.
- **Implementation:** `regcommon/runtime.py`, active only if the stack parameter `FaultInjectionEnabled` is `true` (default `false`).
- **Consequence:** It must stay disabled in production, because anyone who can upload files could trigger failures.

## 6. Deployment and configuration

Requirements: an AWS account, AWS CLI v2 (`aws login` needs 2.32 or later), Python 3.12 or later, and Bash (macOS, Linux or WSL).

```bash
aws login                      # or: aws configure
export AWS_DEFAULT_REGION=eu-north-1   # or another region that your account supports

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

scripts/deploy.sh FaultInjectionEnabled=true
python database/seed.py --reset
```

`deploy.sh` builds one package per function, uploads them and deploys the stack `se4458-registration`.
Set `STACK` to use another name. Parameters are passed as `Name=Value`:

| Parameter | Default | Meaning |
|---|---|---|
| `OpenSemester` | `2026-FALL` | Semester open for registration and covered by the report |
| `ReportSchedule` | `rate(5 minutes)` | For production, for example `rate(1 hour)` |
| `ReportScheduleState` | `ENABLED` | `DISABLED` stops the schedule |
| `ReportLookbackMinutes` | `0` | 0 = since registration opened |
| `FaultInjectionEnabled` | `false` | Needed only for tests T9 and T10 |
| `LogRetentionDays` | `14` | CloudWatch log retention |

Submit a request:

```bash
aws s3 cp samples/T01-valid.json s3://<RegistrationsBucketName>/incoming/T01-valid.json
# or, for one or more sample files:
scripts/submit.sh T01-valid
```

Stop the schedule, or delete everything including the stored data:

```bash
scripts/schedule.sh DISABLED
scripts/teardown.sh --yes
```

The repository contains no credentials. The AWS CLI keeps them outside the project folder.

## 7. Tests and results

| Test | Input (`samples/`) | Expected result | Actual result on AWS |
|---|---|---|---|
| T1 Valid request | `T01-valid` | `APPROVED`, 3 enrolments | `APPROVED`, 3 enrolments |
| T2 Invalid or ineligible | `T02a`–`T02d` | `REJECTED`: inactive, unknown student, no courses, not JSON | All four `REJECTED` with these reasons |
| T3 Outstanding tuition | `T03` | `REJECTED`, `TUITION_OUTSTANDING` | `REJECTED`, `TUITION_OUTSTANDING` |
| T4 Prerequisite missing | `T04` | SE4470 rejected, ELEC1001 approved | SE4470 `PREREQUISITE_NOT_SATISFIED`, ELEC1001 approved |
| T5 No capacity | `T05` | SE4490 rejected, ELEC1001 approved | SE4490 `SECTION_FULL`, ELEC1001 approved |
| T6 Multiple courses | `T06` | 5 courses evaluated, 3 approved | 5 evaluated, 3 approved |
| T7 Timetable conflict | `T07a`, `T07b` | Conflict within the request and with an enrolment | `TIMETABLE_CONFLICT` in both cases |
| T8 Credit limit | `T08` | Third course rejected at 12 of 12 credits | `CREDIT_LIMIT_EXCEEDED` for the third course |
| T9 Temporary failure | `T09` | Two failures, retry, `APPROVED` | 2 × `TransientServiceError`, then `APPROVED` |
| T10 Permanent failure | `T10a`–`T10c` | `FAILED` and recorded; successful resubmission; notification failure | `FAILED` at CheckSection; then `APPROVED`; notification `FAILED`, registration kept |
| T11 Duplicate | `T11a`, `T11b` | Counters unchanged | `DuplicateIgnored`; `ALREADY_ENROLLED`; counters unchanged |
| T12 Counters | `T12` | Seats +1, credits +6 | Seats 2 → 3, credits 0 → 6 |
| T13 Schedule | - | Report agrees with the database | Started by EventBridge Scheduler; all numbers agree |
| X1–X3 Additional | `X1a/b`, `X2a/b` | Last seat race, credit race, event filter | One approved and one `SECTION_FULL`; 8 of 8 credits; no execution started |

**Detailed results** with every input, expected and actual value

- **[AWS results](docs/test-results/aws-results.md)**: 23 of 23 checks passed. Run on the deployed system in `eu-north-1`, including the start of
  the reporting workflow by EventBridge Scheduler (T13). [Generated report](docs/test-results/aws-sample-report.json).
- [Local results](docs/test-results/local-results.md): earlier run on a local AWS emulator (LocalStack). The emulator
  does not fire schedules, so T13 starts the reporting workflow from the script there.

Run the tests:

```bash
pytest tests/unit
python database/seed.py --reset
python tests/e2e/run_scenarios.py --environment aws
```

The scenario runner only uploads files; EventBridge has to start the workflows. For T13 it waits for
the next run of the schedule, so the schedule must be enabled. The schedule of the deployed demonstration was
disabled after the video was recorded (`scripts/schedule.sh ENABLED` turns it on again).

## 8. Monitoring

- **Step Functions console:** the graph and event history show which state failed, each retry and the error.
- **Requests table:** `failedOperation` and `failureReason` for every failed request.
- **CloudWatch Logs:** full execution history of both workflows, and structured JSON logs of every function
  with `operation`, `registrationId` and `retryCount`.
- **CloudWatch dashboard** `se4458-registration`: executions, Lambda errors and the latest failed operations.
- **CloudWatch alarms:** one per workflow, when an execution fails.

Logs Insights query for a function's log group:

```
fields @timestamp, operation, registrationId, retryCount, errorType, message
| filter level = "ERROR"
| sort @timestamp desc
```

## 9. Architecture and scalability questions

### 9.1 Workflow selection

Both workflows are **Standard**.

- **Volume and duration:** A request takes seconds, so Express would also be possible. However, throttling
  retries can take minutes, and Express executions stop after 5 minutes.
- **Reliability:** Standard executions run exactly once, apart from the retries we define. Asynchronous Express
  executions run at least once. Our claim and transaction would still prevent double enrolment, but
  notifications and duplicate counts could repeat.
- **Monitoring:** Standard keeps the visual history of each execution for 90 days, which shows exactly which
  operation failed.
- **Cost:** Standard is charged per state transition. The three-course request T1 uses 28 transitions, so
  50,000 such requests use 1.4 million transitions, about 35 USD at 0.025 USD per 1,000. Express would be
  much cheaper. For a few registration periods per year, traceability is worth the difference. The full estimate is in [9.6](#96-cost-estimate).

### 9.2 Database selection

DynamoDB was chosen because access is by key and because conditional writes and transactions protect seats
and credits (see [section 4](#4-database-design-and-selection)).

With more concurrent Lambda invocations:

- There are no connections to exhaust. Each call is an independent HTTPS request.
- Students, requests, items and enrolments have different partition keys, so their load spreads.
- A new on-demand table handles up to 4,000 writes and 12,000 reads per second and grows with traffic.
- The limit is a single popular section. All its enrolments update the same item, and one item or partition
  supports about 1,000 write units per second; a transactional write uses two. Simultaneous
  transactions on that item can also cancel each other. This is reported as `TransientServiceError` and retried with jitter.
- The number of successful updates of a section is limited by its capacity. Once it is full, `CheckSection`
  rejects further requests with a read, without a transaction.

### 9.3 Parallel processing

| Operations | Parallel? | Why |
|---|---|---|
| CheckEligibility, CheckTuition | Yes | Independent reads |
| Courses of one request (Map, up to 5 at once) | Yes | These checks of one course do not depend on another course |
| CheckPrerequisites, CheckSection | Yes | Different tables, no shared result |
| SummariseRequests, SummariseSections | Yes | Different tables |
| LoadRequest → ClaimRequest | No | The ID must be known before it can be claimed |
| ClaimRequest → checks | No | A duplicate must stop before any work is done |
| Student checks → course checks | No | Could overlap, but a rejected student would cause unnecessary reads |
| Course checks → PlanEnrolment | No | Conflicts and credits depend on which courses passed |
| PlanEnrolment → CommitEnrolment → PersistResult → SendNotification | No | Each step needs the result of the previous one |

### 9.4 Scalability: 50,000 requests in ten minutes

This is about 83 requests per second on average, with higher peaks. Uploads are not a problem for S3. With
three courses per request, one request needs 28 transitions and 14 Lambda calls.

| Component | Load | Default limit | Effect |
|---|---|---|---|
| Starting executions | 83/s | 150/s after a burst of 800 | Sufficient on average; peaks use the burst allowance |
| **State transitions** | about 2,300/s | **800/s** | The work takes about 29 minutes instead of 10 |
| **Lambda concurrency** | about 1,170 calls/s; about 120 at once if a call takes 0.1 s | 1,000 per account, but **10 in the new account used here** | With 10, the calls alone take about 2 hours |
| **Popular section** | Many updates of one item | See 9.2 | Conflicts and retries |

The limits are the defaults for `eu-north-1` (Stockholm), where the system is deployed. New AWS accounts start with
lower limits, so an increase should be requested before a real registration period. Alternatively, a region such
as `eu-west-1` (Ireland) allows 5,000 state transitions per second by default. Throttled
Lambda calls are retried. Events that cannot start a workflow are retried by EventBridge for up to an hour and then go to
the dead-letter queue. If retries are exhausted, the request is stored as `FAILED` and can be uploaded again.

**How Amazon SQS would help.** EventBridge would send the events to an SQS queue instead of starting
executions directly. A small Lambda function would read the queue and start executions, with its event source
mapping limited by *maximum concurrency*.

- The queue absorbs the peak, and the workflows run at a rate the account can handle.
- Requests wait instead of failing. A message returns to the queue if the start fails, and goes to a
  dead-letter queue after several attempts.
- Queue length and message age show the backlog.
- A FIFO queue with `studentId` as message group would start requests of one student in order. It would not
  replace the database conditions, because executions can still overlap.

Limiting only the starting function controls the start *rate*, not the number of running workflows. For a hard limit, that
function could also check the number of running executions. The price of the queue is latency: students wait longer at
the peak. SQS can deliver a message twice, which `ClaimRequest` already handles.

### 9.5 Data consistency and reliability

**Two students, one last seat.** Both may pass `CheckSection`. Both then send a transaction with the condition
`enrolledCount < maxCapacity`. DynamoDB serialises transactions on the same item, so only one succeeds. The
other changes nothing: no seat, no credits, no enrolment. Its workflow evaluates the courses again, finds
the section full and rejects that course, while its other courses can still be approved. Test X1 shows this.

**One student, two requests above the credit limit.** Checking the total alone is not enough, because both requests could
read the same old value. Each student therefore has one `TermLoads` item per semester with a `version`.
`PlanEnrolment` reads the version before the enrolments, and `CommitEnrolment` succeeds only if it is unchanged. The second
request fails this condition, reads the new total and rejects what no longer fits. The same version also
prevents two simultaneous requests from creating a timetable conflict. Test X2 confirms that the limit holds. In the
local run the requests overlapped and one was evaluated again (37 transitions); in the AWS run they happened to be processed
one after the other. The unit test `test_two_requests_of_one_student_cannot_exceed_the_limit` forces the overlap.

**Failures in between.** If a transaction succeeds but its response is lost, the retry recognises the enrolments of its own
`registrationId` and does not deduct again. If a later step fails permanently, uploading the same file again completes
the request without a second deduction.

### 9.6 Cost estimate

The registration peak of 50,000 requests costs about **41 USD**, or less than 0.001 USD per request.

| Service | One three-course request (T1) | Price | 50,000 requests |
|---|---|---|---|
| Step Functions (Standard) | 28 state transitions | 0.025 USD per 1,000 | 35.00 USD |
| CloudWatch Logs | about 150 KB | 0.54 USD per GB | 4.07 USD |
| DynamoDB (on-demand) | 30 write units, 17 read units | 0.67 and 0.1345 USD per million | 1.12 USD |
| Lambda (arm64, 256 MB) | 14 calls of 0.1 s | 0.20 USD per million calls, 0.0000133 USD per GB-second | 0.37 USD |
| S3 | 1 upload, 1 read | 0.005 and 0.0004 USD per 1,000 | 0.27 USD |
| EventBridge | 1 event | 1.00 USD per million | 0.05 USD |
| **Total** | | | **about 41 USD** |

**Basis.** The prices are the public AWS list prices for `eu-north-1` in December 2026, without tax and free tiers.
Transitions, Lambda calls and log size were measured in test T1 on AWS. The database units were counted from the
operations in the code. In the AWS test run a call of a warm function was billed for about 0.03 s on average and a first call for 1.0 to
1.6 s, so 0.1 s is an assumption that leaves room for some cold starts. This is a calculation, not a bill.

- **The workflow is about 86% of the cost.** This is the price of the visual history explained in 9.1.
- **Logs come second,** because the full input and output of every state is logged. Logging only errors would save most of it.
- **Without requests there is almost no cost.** Lambda and on-demand tables have no hourly price, while an RDS instance
  is paid for every hour it runs. Only stored data, the two alarms and the scheduled report remain.
- **The schedule runs even without requests.** One report uses 5 transitions, so a report every 5 minutes costs about
  1.10 USD per month in transitions. The schedule can be disabled with `scripts/schedule.sh DISABLED`.

## 10. Known limitations

- Students cannot drop a course, change section or join a waiting list.
- Only one semester can be open, and there are no opening and closing times.
- Seats are given in processing order, not strictly in upload order.
- Courses are selected in request order, not optimised.
- Failed requests and failed notifications are not repeated automatically.
- If an execution is stopped or times out, its request stays `PROCESSING`. It can be uploaded again after 15 minutes.
- The files are trusted: the system does not check that the uploader is the named student. In production, uploads would go through an authenticated service.
- The report passes all sections through Step Functions, whose limit is 256 KB. This is enough for roughly 1,000 sections per semester; more would require writing partial results to S3.
- The report reads request counts from an index that can be slightly behind the table.
- If a Lambda function times out or stays throttled after all retries, its error message does not name the operation. The request is stored with `failedOperation = UNKNOWN`, and the failed state must be read from the Step Functions execution.
- The alarms have no notification target.
- The system was not load tested. The figures in 9.4 are calculations based on published AWS quotas and measured transition counts.
