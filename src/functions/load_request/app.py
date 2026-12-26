"""LoadRequest: read the uploaded file from S3 and validate its structure.

An invalid file is a business outcome, not a technical error. The function
returns valid=false with the reasons, and the workflow rejects the request.
"""
import hashlib
import json
import os
import re

from botocore.exceptions import ClientError
from regcommon.data import s3
from regcommon.errors import PermanentServiceError
from regcommon.runtime import operation

MAX_FILE_BYTES = 64 * 1024
MAX_COURSES = 10
REGISTRATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,31}")
SEMESTER = re.compile(r"[0-9]{4}-(SPRING|SUMMER|FALL)")
FAULT_TYPES = {"TRANSIENT", "PERMANENT"}


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def read_object(bucket, key, version_id):
    args = {"Bucket": bucket, "Key": key}
    if version_id:
        args["VersionId"] = version_id
    try:
        response = s3().get_object(**args)
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "NoSuchVersion", "404"):
            raise PermanentServiceError(f"s3://{bucket}/{key} no longer exists") from error
        raise
    return response["Body"].read(MAX_FILE_BYTES + 1)


def parse(body):
    if len(body) > MAX_FILE_BYTES:
        return None, [f"file is larger than {MAX_FILE_BYTES} bytes"]
    try:
        document = json.loads(body.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None, ["file is not valid UTF-8 JSON"]
    if not isinstance(document, dict):
        return None, ["the JSON root must be an object"]
    return document, []


def validate(document, open_semester):
    errors = []
    if not matches(REGISTRATION_ID, document.get("registrationId")):
        errors.append("registrationId is missing or malformed")
    if not matches(IDENTIFIER, document.get("studentId")):
        errors.append("studentId is missing or malformed")
    semester = document.get("semester")
    if not matches(SEMESTER, semester):
        errors.append("semester must look like 2026-FALL")
    elif semester != open_semester:
        errors.append(f"registration is not open for {semester}")
    courses = document.get("courses")
    if not isinstance(courses, list) or not courses:
        errors.append("courses must be a non-empty list")
    elif len(courses) > MAX_COURSES:
        errors.append(f"at most {MAX_COURSES} courses are allowed per request")
    else:
        for line, course in enumerate(courses, start=1):
            if not isinstance(course, dict) or not (
                matches(IDENTIFIER, course.get("courseId"))
                and matches(IDENTIFIER, course.get("sectionId"))
            ):
                errors.append(f"courses[{line}] needs a valid courseId and sectionId")
    return errors


def readable_courses(document):
    """The course lines that can be stored, numbered in request order."""
    courses = document.get("courses")
    if not isinstance(courses, list):
        return []
    return [
        {"lineNo": line, "courseId": c["courseId"], "sectionId": c["sectionId"]}
        for line, c in enumerate(courses[:MAX_COURSES], start=1)
        if isinstance(c, dict)
        and matches(IDENTIFIER, c.get("courseId"))
        and matches(IDENTIFIER, c.get("sectionId"))
    ]


def read_test_fault(document):
    if os.environ.get("FAULT_INJECTION_ENABLED") != "true":
        return None
    fault = document.get("testFault")
    if not isinstance(fault, dict) or fault.get("type") not in FAULT_TYPES:
        return None
    failures = fault.get("failures", 1)
    return {
        "operation": str(fault.get("operation")),
        "type": fault["type"],
        "failures": failures if type(failures) is int else 1,
    }


def payload_hash(document, body):
    """Fingerprint of the business content; formatting and testFault are ignored."""
    if document is None:
        return hashlib.sha256(body).hexdigest()
    content = {k: v for k, v in document.items() if k != "testFault"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


@operation("LoadRequest")
def handler(event, _context):
    source = event["object"]
    bucket, key, version_id = event["bucket"], source["key"], source.get("version-id")
    body = read_object(bucket, key, version_id)
    document, errors = parse(body)
    fields = document or {}
    if document is not None:
        errors = validate(document, os.environ["OPEN_SEMESTER"])

    if matches(REGISTRATION_ID, fields.get("registrationId")):
        registration_id = fields["registrationId"]
    else:
        # The rejection still needs a stable key, so derive one from the upload.
        origin = f"{bucket}/{key}/{version_id}"
        registration_id = "INVALID-" + hashlib.sha256(origin.encode()).hexdigest()[:16]

    def text(pattern, name):
        return fields[name] if matches(pattern, fields.get(name)) else "UNKNOWN"

    return {
        "registrationId": registration_id,
        "studentId": text(IDENTIFIER, "studentId"),
        "semester": text(SEMESTER, "semester"),
        "courses": readable_courses(fields),
        "valid": not errors,
        "errorText": "; ".join(errors),
        "payloadHash": payload_hash(document, body),
        "testFault": read_test_fault(fields),
    }
