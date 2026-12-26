#!/usr/bin/env bash
# Package and deploy the whole system with CloudFormation.
# Usage: scripts/deploy.sh [ParameterName=Value ...]
set -euo pipefail
cd "$(dirname "$0")/.."

STACK="${STACK:-se4458-registration}"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
ARTIFACTS="${STACK}-artifacts-${ACCOUNT}"

# Every function gets its own self-contained package: its handler + shared code.
rm -rf .build
for dir in src/functions/*/; do
  package=".build/functions/$(basename "$dir")"
  mkdir -p "$package/regcommon"
  cp "$dir"*.py "$package/"
  cp src/common/regcommon/*.py "$package/regcommon/"
done

aws s3api head-bucket --bucket "$ARTIFACTS" >/dev/null 2>&1 || aws s3 mb "s3://$ARTIFACTS"

aws cloudformation package \
  --template-file infrastructure/template.yaml \
  --s3-bucket "$ARTIFACTS" \
  --output-template-file .build/packaged.yaml >/dev/null

aws cloudformation deploy \
  --stack-name "$STACK" \
  --template-file .build/packaged.yaml \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND \
  --no-fail-on-empty-changeset \
  ${1:+--parameter-overrides "$@"}

aws cloudformation describe-stacks --stack-name "$STACK" \
  --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' --output table
