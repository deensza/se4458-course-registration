"""StoreReport: combine both summaries into one JSON report and save it to S3."""
import json
import os

from regcommon.data import now_iso, s3
from regcommon.runtime import operation


@operation("StoreReport")
def handler(event, _context):
    requests, sections = event["requests"], event["sections"]
    report = {
        "reportGeneratedAt": now_iso(),
        "semester": event["semester"],
        "reportingPeriod": {
            "start": requests.pop("periodStart") or "registration opening",
            "end": requests.pop("periodEnd"),
        },
        "noRequestsInPeriod": requests["totalProcessedRequests"] == 0,
        "registrationRequests": requests,
        "courseSections": sections["sections"],
        "fullCourseSections": sections["fullSections"],
    }
    # The scheduled time names the file, so a retry overwrites its own report.
    stamp = event["scheduledTime"].replace(":", "-")
    key = f"reports/{event['semester']}/{stamp}.json"
    s3().put_object(
        Bucket=os.environ["REPORTS_BUCKET"],
        Key=key,
        Body=json.dumps(report, indent=2).encode(),
        ContentType="application/json",
    )
    return {"bucket": os.environ["REPORTS_BUCKET"], "key": key}
