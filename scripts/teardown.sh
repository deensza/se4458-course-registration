#!/usr/bin/env bash
# Delete every AWS resource of the project, including all stored data.
# Usage: scripts/teardown.sh --yes
set -euo pipefail
STACK="${STACK:-se4458-registration}"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"

if [[ "${1:-}" != "--yes" ]]; then
  echo "This permanently deletes stack '$STACK' and its data in account $ACCOUNT."
  echo "Run again with --yes to continue."
  exit 1
fi

empty_bucket() { # removes all object versions and delete markers
  local bucket="$1" batch
  aws s3api head-bucket --bucket "$bucket" >/dev/null 2>&1 || return 0
  while true; do
    batch="$(aws s3api list-object-versions --bucket "$bucket" --max-items 500 --output json \
      --query '{Objects: [Versions, DeleteMarkers][] | [?@].{Key: Key, VersionId: VersionId}}')"
    [[ "$batch" == *'"Key"'* ]] || break
    aws s3api delete-objects --bucket "$bucket" --delete "$batch" >/dev/null
  done
}

for name in registrations reports artifacts; do empty_bucket "${STACK}-${name}-${ACCOUNT}"; done
aws cloudformation delete-stack --stack-name "$STACK"
aws cloudformation wait stack-delete-complete --stack-name "$STACK"
aws s3api delete-bucket --bucket "${STACK}-artifacts-${ACCOUNT}" 2>/dev/null || true
echo "Stack $STACK deleted."
