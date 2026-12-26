#!/usr/bin/env bash
# Turn the scheduled report on or off. Usage: scripts/schedule.sh ENABLED|DISABLED
set -euo pipefail
STATE="${1:?ENABLED or DISABLED}"
NAME="${STACK:-se4458-registration}-registration-report"
CURRENT="$(aws scheduler get-schedule --name "$NAME" --output json \
  --query '{Name: Name, Description: Description, ScheduleExpression: ScheduleExpression, FlexibleTimeWindow: FlexibleTimeWindow, Target: Target}')"
aws scheduler update-schedule --cli-input-json "$CURRENT" --state "$STATE" >/dev/null
echo "$NAME is now $STATE"
