#!/usr/bin/env bash
# Upload registration files to S3; EventBridge then starts the workflow.
# Usage: scripts/submit.sh T01-valid [T03-outstanding-tuition ...]
set -euo pipefail
cd "$(dirname "$0")/.."
STACK="${STACK:-se4458-registration}"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
for sample in "$@"; do
  aws s3 cp "samples/$sample.json" "s3://${STACK}-registrations-${ACCOUNT}/incoming/$sample.json"
done
