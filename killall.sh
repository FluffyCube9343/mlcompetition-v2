#!/usr/bin/env bash
#
# killall.sh - remove what deploy.sh made: the Lambdas, network, roles and image.
# Scores and submission history are KEPT unless you ask for them to go too.
#
#   ./killall.sh                     # keeps the history
#   ./killall.sh --delete-history    # also deletes every score and upload
#
# Run ./kill-web.sh first to take the website down.

set -euo pipefail

REGION="${REGION:-us-east-1}"
export AWS_PAGER=""

# the same names as deploy.sh
TEAMS="competition-teams"
SUBMISSIONS="competition-submissions"
REPO="competition-runner"
NET="competition-runner-net"
FUNCTIONS="competition-runner competition-grader"
ROLES="competition-runner-role competition-grader-role competition-submission-role"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
BUCKET="competition-files-${ACCOUNT}-${REGION}"

HISTORY=no
case "${1:-}" in
  "") ;;
  --delete-history) HISTORY=yes ;;
  *) echo "Unknown option: $1" >&2; exit 1 ;;
esac

echo "This removes the grader, runner, private network, roles and runner image"
echo "in ${REGION} (account ${ACCOUNT})."
[ "$HISTORY" = yes ] || echo "Scores and submission history will be kept."
read -r -p "Type 'delete' to go ahead: " answer
[ "$answer" = "delete" ] || { echo "Stopped. Nothing was deleted."; exit 1; }
if [ "$HISTORY" = yes ]; then
  echo
  echo "You also asked to delete EVERY score, uploaded script and result."
  echo "This can't be undone, and you'd have nothing to look at if there was an attack."
  read -r -p "Type 'delete history' to go ahead: " answer
  [ "$answer" = "delete history" ] || { echo "Stopped. Nothing was deleted."; exit 1; }
fi

echo "==> Lambdas"
for f in $FUNCTIONS; do
  if aws lambda get-function --function-name "$f" --region "$REGION" >/dev/null 2>&1; then
    aws lambda delete-function --function-name "$f" --region "$REGION" >/dev/null
    echo "    deleted $f"
  fi
done

echo "==> Roles"
for role in $ROLES; do
  aws iam get-role --role-name "$role" >/dev/null 2>&1 || continue
  for arn in $(aws iam list-attached-role-policies --role-name "$role" --query 'AttachedPolicies[].PolicyArn' --output text); do
    aws iam detach-role-policy --role-name "$role" --policy-arn "$arn"
  done
  for name in $(aws iam list-role-policies --role-name "$role" --query 'PolicyNames[]' --output text); do
    aws iam delete-role-policy --role-name "$role" --policy-name "$name"
  done
  aws iam delete-role --role-name "$role"
  echo "    deleted $role"
done

echo "==> Runner image"
if aws ecr describe-repositories --repository-names "$REPO" --region "$REGION" >/dev/null 2>&1; then
  aws ecr delete-repository --repository-name "$REPO" --force --region "$REGION" >/dev/null
  echo "    deleted $REPO"
fi

if [ "$HISTORY" = yes ]; then
  echo "==> Scores and uploads"
  for t in "$TEAMS" "$SUBMISSIONS"; do
    if aws dynamodb describe-table --table-name "$t" --region "$REGION" >/dev/null 2>&1; then
      aws dynamodb delete-table --table-name "$t" --region "$REGION" >/dev/null
      echo "    deleted $t"
    fi
  done
  if aws s3api head-bucket --bucket "$BUCKET" --region "$REGION" >/dev/null 2>&1; then
    # old versions have to go too before AWS will delete the bucket
    for kind in Versions DeleteMarkers; do
      while true; do
        BATCH="$(aws s3api list-object-versions --bucket "$BUCKET" --region "$REGION" --max-items 500 \
          --query "{Quiet: \`true\`, Objects: ${kind}[].{Key: Key, VersionId: VersionId}}" --output json)"
        case "$BATCH" in *VersionId*) ;; *) break ;; esac
        aws s3api delete-objects --bucket "$BUCKET" --region "$REGION" --delete "$BATCH" >/dev/null
      done
    done
    aws s3api delete-bucket --bucket "$BUCKET" --region "$REGION"
    echo "    deleted $BUCKET"
  fi
fi

echo "==> Private network"
VPC="$(aws ec2 describe-vpcs --filters "Name=tag:Name,Values=${NET}" \
  --query 'Vpcs[0].VpcId' --output text --region "$REGION")"
if [ "$VPC" != "None" ]; then
  for id in $(aws ec2 describe-vpc-endpoints --region "$REGION" \
      --filters "Name=vpc-id,Values=${VPC}" Name=vpc-endpoint-state,Values=available,pending \
      --query 'VpcEndpoints[].VpcEndpointId' --output text); do
    aws ec2 delete-vpc-endpoints --vpc-endpoint-ids "$id" --region "$REGION" >/dev/null
  done
  network_gone() {
    local id
    for id in $(aws ec2 describe-subnets --filters "Name=vpc-id,Values=${VPC}" \
        --query 'Subnets[].SubnetId' --output text --region "$REGION"); do
      aws ec2 delete-subnet --subnet-id "$id" --region "$REGION" >/dev/null 2>&1 || return 1
    done
    for id in $(aws ec2 describe-security-groups --region "$REGION" \
        --filters "Name=vpc-id,Values=${VPC}" "Name=group-name,Values=${NET}" \
        --query 'SecurityGroups[].GroupId' --output text); do
      aws ec2 delete-security-group --group-id "$id" --region "$REGION" >/dev/null 2>&1 || return 1
    done
    aws ec2 delete-vpc --vpc-id "$VPC" --region "$REGION" >/dev/null 2>&1
  }
  # Lambda can hold its network connections for a while after it's deleted
  for try in 1 2 3 4 5 6 7 8 9 10; do
    if network_gone; then echo "    deleted ${NET}"; break; fi
    if [ "$try" = 10 ]; then
      echo "    AWS is still releasing the network. It costs nothing; run this again in half an hour."
    else
      echo "    still in use, trying again in 30 seconds (${try}/10)"
      sleep 30
    fi
  done
fi
[ "$HISTORY" = yes ] || echo "==> Kept: tables ${TEAMS} and ${SUBMISSIONS}, bucket ${BUCKET}"
echo "==> Done."
