# DynamoDB data model

Ten on-demand tables, created by [`infrastructure/template.yaml`](../infrastructure/template.yaml).
PK = partition key, SK = sort key.

| Table | Key | Attributes | Assignment entity |
|---|---|---|---|
| Students | PK `studentId` | `name`, `eligibilityStatus`, `tuitionStatus`, `maxCredits` | Students |
| Courses | PK `courseId` | `courseName`, `credits` | Courses |
| Sections | PK `courseId`, SK `semesterSection` (`2026-FALL#01`) | `sectionId`, `semester`, `maxCapacity`, `enrolledCount`, `timetable` | Course Sections |
| Prerequisites | PK `courseId`, SK `prerequisiteCourseId` | - | Course Prerequisites |
| AcademicHistory | PK `studentId`, SK `courseId` | `completionStatus`, `grade` | Academic History |
| Requests | PK `registrationId` | `studentId`, `semester`, `reportSemester`, `processingStatus`, `receivedAt`, `processedAt`, `rejectionReasons`, `rejectionDetail`, `notificationStatus`, `executionId`, `payloadHash`, `leaseExpiresAt`, `sourceKey`, `duplicateAttempts`, `lastDuplicateAt`, `enrolmentCommitted`, `failedOperation`, `failureReason` | Registration Requests |
| Items | PK `registrationId`, SK `itemKey` (`01#SE4458#01`) | `courseId`, `sectionId`, `registrationStatus`, `rejectionReason`, `rejectionReasons`, `rejectionDetail`, `processedAt` | Registration Items |
| Enrolments | PK `studentId`, SK `semesterCourse` (`2026-FALL#SE4458`) | `sectionId`, `credits`, `timetable`, `registrationId`, `enrolledAt` | current enrolments |
| TermLoads | PK `studentId`, SK `semester` | `registeredCredits`, `version`, `updatedAt` | credit total and optimistic lock |
| Notifications | PK `registrationId` | `studentId`, `channel`, `message`, `sentAt` | simulated notifications |

Indexes:

- `Requests / semester-processedAt-index` (PK `reportSemester`, SK `processedAt`) lets the report read
  one semester and period. Requests in progress have no `processedAt`, so they are not in the index.
- `Sections / semester-index` (PK `semester`, SK `courseId`, keys only) lists the sections of a semester.
  It holds no counters, so an enrolment does not cause an index write.

Values:

- `eligibilityStatus`: `ELIGIBLE`, `INACTIVE`. `tuitionStatus`: `PAID`, `OUTSTANDING`.
- `completionStatus`: `COMPLETED`, `FAILED`, `IN_PROGRESS`.
- `timetable`: list of `{day, start, end}` with 24-hour `HH:MM` times.
- `processingStatus`: `PROCESSING`, `APPROVED`, `PARTIALLY_APPROVED`, `REJECTED`, `FAILED`.
- `registrationStatus`: `APPROVED`, `REJECTED`.
- `notificationStatus`: `PENDING`, `SENT`, `FAILED`.
- `rejectionReason` for the whole request: `INVALID_REQUEST`, `STUDENT_NOT_FOUND`, `STUDENT_NOT_ELIGIBLE`, `TUITION_OUTSTANDING`.
- `rejectionReason` for one course: `COURSE_NOT_FOUND`, `SECTION_NOT_FOUND`, `SECTION_FULL`, `COURSE_ALREADY_COMPLETED`,
  `PREREQUISITE_NOT_SATISFIED`, `ALREADY_ENROLLED`, `DUPLICATE_COURSE_IN_REQUEST`, `TIMETABLE_CONFLICT`, `CREDIT_LIMIT_EXCEEDED`.

## Sample data

`seed/*.json` contains fictional students, courses and enrolments. `seed.py` loads them and derives
`enrolledCount` and `registeredCredits` from the seeded enrolments, so counters and enrolments agree.

```bash
python database/seed.py --reset
```

`--reset` deletes all existing items in the ten tables first.
