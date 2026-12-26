"""SendNotification: generate the (simulated) student notification.

The message is stored in the Notifications table and written to the log instead
of being sent by e-mail or SMS. registrationId is the key, so a retry overwrites
the same notification rather than creating a second one.
"""
from regcommon.data import now_iso, table
from regcommon.runtime import log, operation

HEADLINES = {
    "APPROVED": "Your course registration was approved.",
    "PARTIALLY_APPROVED": "Your course registration was partially approved.",
    "REJECTED": "Your course registration was rejected.",
}


def build_message(event):
    lines = [HEADLINES[event["status"]]]
    if event["reasons"]:
        lines.append("Reason: " + ", ".join(event["reasons"]))
    for d in event["decisions"]:
        reasons = f" ({', '.join(d['reasons'])})" if d["reasons"] else ""
        lines.append(f"- {d['courseId']} section {d['sectionId']}: {d['status']}{reasons}")
    return "\n".join(lines)


@operation("SendNotification")
def handler(event, _context):
    now, message = now_iso(), build_message(event)
    table("NOTIFICATIONS").put_item(
        Item={
            "registrationId": event["registrationId"],
            "studentId": event["studentId"],
            "channel": "SIMULATED_EMAIL",
            "message": message,
            "sentAt": now,
        }
    )
    table("REQUESTS").update_item(
        Key={"registrationId": event["registrationId"]},
        UpdateExpression="SET notificationStatus = :sent",
        ExpressionAttributeValues={":sent": "SENT"},
    )
    log("INFO", "simulated notification", studentId=event["studentId"], text=message)
    return {"notificationStatus": "SENT"}
