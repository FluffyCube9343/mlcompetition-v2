#!/usr/bin/env bash
#
# deploy.sh - put the grader, runner, storage and database on AWS, as described by
# competition.yaml. Safe to re-run, and doesn't change any files in this folder.
#
#   ./deploy.sh                      # us-east-1
#   REGION=us-west-2 ./deploy.sh
#
# Then run ./deploy-web.sh for the website.

set -euo pipefail
cd "$(dirname "$0")"

REGION="${REGION:-us-east-1}"
export AWS_PAGER="" PYTHONDONTWRITEBYTECODE=1

# killall.sh uses these same names
TEAMS="competition-teams"
SUBMISSIONS="competition-submissions"
REPO="competition-runner"
RUNNER="competition-runner"
GRADER="competition-grader"
RUNNER_ROLE="competition-runner-role"
GRADER_ROLE="competition-grader-role"
WEB_ROLE="competition-submission-role"
NET="competition-runner-net"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "==> [1/7] Checking"
for tool in aws docker python3; do
  command -v "$tool" >/dev/null || { echo "ERROR: $tool is not installed" >&2; exit 1; }
done
SETTINGS="$(python3 tools/config.py --shell)"
eval "$SETTINGS"   # values are quoted by config.py
docker info >/dev/null 2>&1 || { echo "ERROR: Docker isn't running. Start Docker Desktop first." >&2; exit 1; }
case "$(aws lambda create-function --generate-cli-skeleton 2>/dev/null)" in
  *TenancyConfig*) ;;
  *) echo "ERROR: your aws command is too old for runner isolation. Update the AWS CLI." >&2; exit 1 ;;
esac
[ -n "$(ls -A private 2>/dev/null)" ] || echo "    note: private/ is empty, so score.py will have no answers to read"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
REGISTRY="${ACCOUNT}.dkr.ecr.${REGION}.amazonaws.com"
IMAGE="${REGISTRY}/${REPO}:latest"
BUCKET="competition-files-${ACCOUNT}-${REGION}"
RUNNER_ARN="arn:aws:lambda:${REGION}:${ACCOUNT}:function:${RUNNER}"
GRADER_ARN="arn:aws:lambda:${REGION}:${ACCOUNT}:function:${GRADER}"
echo "    ${COMPETITION}, account ${ACCOUNT}, ${REGION}"

# ---------------------------------------------------------------------------
echo "==> [2/7] Database and file storage"
table_exists() { aws dynamodb describe-table --table-name "$1" --region "$REGION" >/dev/null 2>&1; }
if ! table_exists "$TEAMS"; then
  aws dynamodb create-table --table-name "$TEAMS" --billing-mode PAY_PER_REQUEST \
    --attribute-definitions AttributeName=competition,AttributeType=S AttributeName=team,AttributeType=S \
    --key-schema AttributeName=competition,KeyType=HASH AttributeName=team,KeyType=RANGE \
    --region "$REGION" >/dev/null
fi
if ! table_exists "$SUBMISSIONS"; then
  aws dynamodb create-table --table-name "$SUBMISSIONS" --billing-mode PAY_PER_REQUEST \
    --attribute-definitions AttributeName=id,AttributeType=S AttributeName=team,AttributeType=S \
      AttributeName=submitted_at,AttributeType=N \
    --key-schema AttributeName=id,KeyType=HASH \
    --global-secondary-indexes "IndexName=by-team,KeySchema=[{AttributeName=team,KeyType=HASH},{AttributeName=submitted_at,KeyType=RANGE}],Projection={ProjectionType=ALL}" \
    --region "$REGION" >/dev/null
fi
for t in "$TEAMS" "$SUBMISSIONS"; do
  aws dynamodb wait table-exists --table-name "$t" --region "$REGION"
done

if ! aws s3api head-bucket --bucket "$BUCKET" --region "$REGION" >/dev/null 2>&1; then
  if [ "$REGION" = "us-east-1" ]; then
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" >/dev/null
  else
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
      --create-bucket-configuration "LocationConstraint=${REGION}" >/dev/null
  fi
fi
aws s3api put-public-access-block --bucket "$BUCKET" --region "$REGION" \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
# keep the old copy if anything in the history is ever overwritten
aws s3api put-bucket-versioning --bucket "$BUCKET" --region "$REGION" \
  --versioning-configuration Status=Enabled
# only data/ goes here; private/ is packed inside the grader and goes nowhere else
aws s3 sync data "s3://${BUCKET}/competitions/${COMPETITION}/data" --delete \
  --exclude "*.DS_Store" --region "$REGION" --only-show-errors

# ---------------------------------------------------------------------------
echo "==> [3/7] Private network (no internet)"
first() { [ "$1" = "None" ] || echo "$1"; }
VPC="$(first "$(aws ec2 describe-vpcs --filters "Name=tag:Name,Values=${NET}" \
  --query 'Vpcs[0].VpcId' --output text --region "$REGION")")"
if [ -z "$VPC" ]; then
  VPC="$(aws ec2 create-vpc --cidr-block 10.77.0.0/16 --region "$REGION" \
    --tag-specifications "ResourceType=vpc,Tags=[{Key=Name,Value=${NET}}]" \
    --query Vpc.VpcId --output text)"
  aws ec2 wait vpc-available --vpc-ids "$VPC" --region "$REGION"
fi

subnets() {
  aws ec2 describe-subnets --filters "Name=vpc-id,Values=${VPC}" \
    --query "Subnets[].$1" --output text --region "$REGION"
}
HAVE="$(subnets CidrBlock)"
i=0
# Lambda can't use zone use1-az3
for zone in $(aws ec2 describe-availability-zones --region "$REGION" \
    --filters Name=zone-type,Values=availability-zone \
    --query "AvailabilityZones[?ZoneId!='use1-az3'].ZoneName" --output text); do
  [ "$i" -lt 2 ] || break
  case "$HAVE" in
    *"10.77.${i}.0/24"*) ;;
    *) aws ec2 create-subnet --vpc-id "$VPC" --cidr-block "10.77.${i}.0/24" \
         --availability-zone "$zone" --region "$REGION" >/dev/null ;;
  esac
  i=$((i + 1))
done
SUBNETS="$(subnets SubnetId | tr -s '[:space:]' ',' | sed 's/,$//')"

# The one way out is S3, and only this bucket. Without the bucket rule, team code
# could copy data to a bucket of its own.
S3_ONLY="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":\"*\",\"Action\":[\"s3:GetObject\",\"s3:PutObject\"],\"Resource\":\"arn:aws:s3:::${BUCKET}/*\"}]}"
ENDPOINT="$(first "$(aws ec2 describe-vpc-endpoints --region "$REGION" \
  --filters "Name=vpc-id,Values=${VPC}" Name=vpc-endpoint-state,Values=available,pending \
  --query 'VpcEndpoints[0].VpcEndpointId' --output text)")"
if [ -z "$ENDPOINT" ]; then
  ROUTES="$(aws ec2 describe-route-tables --filters "Name=vpc-id,Values=${VPC}" \
    --query 'RouteTables[0].RouteTableId' --output text --region "$REGION")"
  aws ec2 create-vpc-endpoint --vpc-id "$VPC" --vpc-endpoint-type Gateway \
    --service-name "com.amazonaws.${REGION}.s3" --route-table-ids "$ROUTES" \
    --policy-document "$S3_ONLY" --region "$REGION" >/dev/null
else
  aws ec2 modify-vpc-endpoint --vpc-endpoint-id "$ENDPOINT" \
    --policy-document "$S3_ONLY" --region "$REGION" >/dev/null
fi

# firewall: nothing in, and out only to S3. Runners can't talk to each other.
SG="$(first "$(aws ec2 describe-security-groups --region "$REGION" \
  --filters "Name=vpc-id,Values=${VPC}" "Name=group-name,Values=${NET}" \
  --query 'SecurityGroups[0].GroupId' --output text)")"
if [ -z "$SG" ]; then
  SG="$(aws ec2 create-security-group --group-name "$NET" --vpc-id "$VPC" \
    --description "competition runner, S3 only" --query GroupId --output text --region "$REGION")"
fi
if [ "$(aws ec2 describe-security-groups --group-ids "$SG" --region "$REGION" \
    --query "length(SecurityGroups[0].IpPermissionsEgress[?IpProtocol=='-1'])" --output text)" != "0" ]; then
  aws ec2 revoke-security-group-egress --group-id "$SG" --region "$REGION" \
    --ip-permissions 'IpProtocol=-1,IpRanges=[{CidrIp=0.0.0.0/0}]' >/dev/null
fi
if [ "$(aws ec2 describe-security-groups --group-ids "$SG" --region "$REGION" \
    --query "length(SecurityGroups[0].IpPermissionsEgress)" --output text)" = "0" ]; then
  S3_LIST="$(aws ec2 describe-prefix-lists --region "$REGION" \
    --filters "Name=prefix-list-name,Values=com.amazonaws.${REGION}.s3" \
    --query 'PrefixLists[0].PrefixListId' --output text)"
  aws ec2 authorize-security-group-egress --group-id "$SG" --region "$REGION" \
    --ip-permissions "IpProtocol=tcp,FromPort=443,ToPort=443,PrefixListIds=[{PrefixListId=${S3_LIST}}]" >/dev/null
fi

GATEWAYS="$(aws ec2 describe-internet-gateways --filters "Name=attachment.vpc-id,Values=${VPC}" \
  --query 'length(InternetGateways)' --output text --region "$REGION")"
if [ "$GATEWAYS" != "0" ]; then
  echo "ERROR: ${NET} has an internet gateway attached. Remove it and re-run." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
echo "==> [4/7] Permissions"
role() {  # name, who can use it
  aws iam get-role --role-name "$1" >/dev/null 2>&1 ||
    aws iam create-role --role-name "$1" --assume-role-policy-document \
      "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":$2},\"Action\":\"sts:AssumeRole\"}]}" >/dev/null
}
allow() {  # role, policy name, statements
  aws iam put-role-policy --role-name "$1" --policy-name "$2" \
    --policy-document "{\"Version\":\"2012-10-17\",\"Statement\":[$3]}"
}
TABLES="arn:aws:dynamodb:${REGION}:${ACCOUNT}:table"
FILES="arn:aws:s3:::${BUCKET}"

role "$RUNNER_ROLE" '"lambda.amazonaws.com"'
# Lambda needs network permissions to join the private network. The deny takes them
# away from code running inside the runner, which leaves it with logs only.
aws iam attach-role-policy --role-name "$RUNNER_ROLE" \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole
allow "$RUNNER_ROLE" no-network-changes \
  "{\"Effect\":\"Deny\",\"Action\":\"ec2:*\",\"Resource\":\"*\",\"Condition\":{\"ArnEquals\":{\"lambda:SourceFunctionArn\":\"${RUNNER_ARN}\"}}}"

role "$GRADER_ROLE" '"lambda.amazonaws.com"'
allow "$GRADER_ROLE" grader-policy \
  "{\"Effect\":\"Allow\",\"Action\":[\"logs:CreateLogGroup\",\"logs:CreateLogStream\",\"logs:PutLogEvents\"],\"Resource\":\"arn:aws:logs:*:*:*\"},
   {\"Effect\":\"Allow\",\"Action\":\"lambda:InvokeFunction\",\"Resource\":\"${RUNNER_ARN}\"},
   {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:GetItem\",\"dynamodb:UpdateItem\"],\"Resource\":\"${TABLES}/${TEAMS}\"},
   {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:PutItem\",\"dynamodb:UpdateItem\"],\"Resource\":\"${TABLES}/${SUBMISSIONS}\"},
   {\"Effect\":\"Allow\",\"Action\":\"s3:GetObject\",\"Resource\":[\"${FILES}/competitions/*\",\"${FILES}/submissions/*\"]},
   {\"Effect\":\"Allow\",\"Action\":\"s3:PutObject\",\"Resource\":[\"${FILES}/submissions/*/results/*\",\"${FILES}/submissions/*/printed/*\"]}"

role "$WEB_ROLE" '["ecs-tasks.amazonaws.com","ec2.amazonaws.com"]'
allow "$WEB_ROLE" submission-policy \
  "{\"Effect\":\"Allow\",\"Action\":\"lambda:InvokeFunction\",\"Resource\":\"${GRADER_ARN}\"},
   {\"Effect\":\"Allow\",\"Action\":\"s3:PutObject\",\"Resource\":\"${FILES}/submissions/*/files/*\"},
   {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:GetItem\",\"dynamodb:Query\"],\"Resource\":\"${TABLES}/${TEAMS}\"}"
echo "    waiting for permissions to take effect"
sleep "${IAM_WAIT:-15}"

# ---------------------------------------------------------------------------
echo "==> [5/7] Runner image"
aws ecr describe-repositories --repository-names "$REPO" --region "$REGION" >/dev/null 2>&1 ||
  aws ecr create-repository --repository-name "$REPO" --region "$REGION" >/dev/null
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"
# amd64 even on an Apple Silicon Mac
docker build --provenance=false --sbom=false --platform linux/amd64 \
  --build-arg "PACKAGES=${PACKAGES}" -t "$IMAGE" runner-lambda/
docker push "$IMAGE"

# ---------------------------------------------------------------------------
echo "==> [6/7] Runner"
exists() { aws lambda get-function --function-name "$1" --region "$REGION" >/dev/null 2>&1; }
settled() { aws lambda wait function-updated --function-name "$1" --region "$REGION"; }

# isolation can only be chosen when the function is created
if exists "$RUNNER"; then
  NOW="$(aws lambda get-function-configuration --function-name "$RUNNER" --region "$REGION" \
    --query TenancyConfig.TenantIsolationMode --output text)"
  if [ "$NOW" != "$ISOLATION" ]; then
    echo "    isolation changed, so the runner is being replaced"
    aws lambda delete-function --function-name "$RUNNER" --region "$REGION" >/dev/null
    while exists "$RUNNER"; do sleep 3; done
  fi
fi
RUNNER_SETTINGS=(--memory-size "$RUNNER_MEMORY" --timeout "$RUNNER_TIMEOUT"
  --role "arn:aws:iam::${ACCOUNT}:role/${RUNNER_ROLE}"
  --vpc-config "SubnetIds=${SUBNETS},SecurityGroupIds=${SG}")
if exists "$RUNNER"; then
  aws lambda update-function-configuration --function-name "$RUNNER" \
    "${RUNNER_SETTINGS[@]}" --region "$REGION" >/dev/null
  settled "$RUNNER"
  aws lambda update-function-code --function-name "$RUNNER" --image-uri "$IMAGE" --region "$REGION" >/dev/null
else
  if [ "$ISOLATION" != "None" ]; then
    RUNNER_SETTINGS+=(--tenancy-config "TenantIsolationMode=${ISOLATION}")
  fi
  aws lambda create-function --function-name "$RUNNER" --package-type Image \
    --code "ImageUri=${IMAGE}" "${RUNNER_SETTINGS[@]}" --region "$REGION" >/dev/null
  aws lambda wait function-active --function-name "$RUNNER" --region "$REGION"
fi
settled "$RUNNER"

# ---------------------------------------------------------------------------
echo "==> [7/7] Grader"
# Lambda's built-in boto3 can be too old to know about isolation, so bring our own
python3 -m pip install --quiet --quiet --no-warn-conflicts --disable-pip-version-check --root-user-action ignore --target "$TMP/libraries" "boto3>=1.41"
python3 tools/package_grader.py "$TMP/grader.zip" "$TMP/libraries"
GRADER_SETTINGS=(--memory-size 1024 --timeout "$GRADER_TIMEOUT"
  --role "arn:aws:iam::${ACCOUNT}:role/${GRADER_ROLE}"
  --environment "Variables={RUNNER_FUNCTION_NAME=${RUNNER},TEAMS_TABLE=${TEAMS},SUBMISSIONS_TABLE=${SUBMISSIONS},BUCKET=${BUCKET}}")
if exists "$GRADER"; then
  aws lambda update-function-configuration --function-name "$GRADER" \
    "${GRADER_SETTINGS[@]}" --region "$REGION" >/dev/null
  settled "$GRADER"
  aws lambda update-function-code --function-name "$GRADER" \
    --zip-file "fileb://${TMP}/grader.zip" --region "$REGION" >/dev/null
else
  aws lambda create-function --function-name "$GRADER" --runtime python3.12 \
    --handler lambda_function.handler --zip-file "fileb://${TMP}/grader.zip" \
    "${GRADER_SETTINGS[@]}" --region "$REGION" >/dev/null
  aws lambda wait function-active --function-name "$GRADER" --region "$REGION"
fi
settled "$GRADER"

echo "==> Done. Next, run ./deploy-web.sh to put the website up."
