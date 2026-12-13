#!/usr/bin/env bash
# One-time AWS setup for sap-aws-sync. Run it in AWS CloudShell (it uses the
# CloudShell login; no access keys are created or stored anywhere).
#
# It creates:
#   1. the GitHub OIDC identity provider, so GitHub Actions can get short-lived
#      AWS credentials without any stored secret;
#   2. the role s4sync-deploy, which only this repository's main branch can
#      assume, allowed to manage only resources whose names start with s4sync-;
#   3. the bucket s4sync-tfstate-<account> for Terraform state (versioned,
#      encrypted, public access blocked).
#
# It is safe to run twice: existing pieces are kept.
set -euo pipefail

REPO="Maheen-Joga/sap-aws-sync"
# GitHub now puts the owner and repository IDs into the OIDC subject
# ("repo:owner@<id>/name@<id>:ref:..."). Pinning the IDs also means a deleted
# and re-created repository with the same name cannot assume the role.
REPO_WITH_IDS="Maheen-Joga@188437210/sap-aws-sync@1477886458"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGION=${AWS_REGION:-$(aws configure get region)}
STATE_BUCKET="s4sync-tfstate-${ACCOUNT}"
PROVIDER_ARN="arn:aws:iam::${ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"

echo "Account ${ACCOUNT}, region ${REGION}"

# 1. GitHub OIDC provider
if aws iam get-open-id-connect-provider --open-id-connect-provider-arn "$PROVIDER_ARN" >/dev/null 2>&1; then
  echo "OIDC provider exists"
else
  aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com \
    --client-id-list sts.amazonaws.com >/dev/null
  echo "OIDC provider created"
fi

# 2. Deploy role: only pushes to main of this repository may assume it
cat > /tmp/trust.json <<EOF
{"Version": "2012-10-17", "Statement": [{
  "Effect": "Allow",
  "Principal": {"Federated": "${PROVIDER_ARN}"},
  "Action": "sts:AssumeRoleWithWebIdentity",
  "Condition": {
    "StringEquals": {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                     "token.actions.githubusercontent.com:sub": "repo:${REPO_WITH_IDS}:ref:refs/heads/main"}}}]}
EOF

cat > /tmp/deploy-policy.json <<EOF
{"Version": "2012-10-17", "Statement": [
  {"Sid": "State", "Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
   "Resource": ["arn:aws:s3:::${STATE_BUCKET}", "arn:aws:s3:::${STATE_BUCKET}/*"]},
  {"Sid": "Buckets", "Effect": "Allow", "Action": "s3:*",
   "Resource": ["arn:aws:s3:::s4sync-data-*", "arn:aws:s3:::s4sync-data-*/*"]},
  {"Sid": "Table", "Effect": "Allow", "Action": "dynamodb:*",
   "Resource": "arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/s4sync-*"},
  {"Sid": "Function", "Effect": "Allow", "Action": "lambda:*",
   "Resource": "arn:aws:lambda:${REGION}:${ACCOUNT}:function:s4sync-*"},
  {"Sid": "Schedule", "Effect": "Allow", "Action": "scheduler:*",
   "Resource": ["arn:aws:scheduler:${REGION}:${ACCOUNT}:schedule/default/s4sync-*",
                "arn:aws:scheduler:${REGION}:${ACCOUNT}:schedule-group/default"]},
  {"Sid": "Logs", "Effect": "Allow", "Action": "logs:*",
   "Resource": ["arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/lambda/s4sync-*",
                "arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/lambda/s4sync-*:*"]},
  {"Sid": "Alarms", "Effect": "Allow", "Action": ["cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms",
   "cloudwatch:TagResource", "cloudwatch:UntagResource", "cloudwatch:ListTagsForResource"],
   "Resource": "arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:s4sync-*"},
  {"Sid": "ReadOnlyDescribe", "Effect": "Allow",
   "Action": ["cloudwatch:DescribeAlarms", "logs:DescribeLogGroups", "lambda:ListFunctions", "sts:GetCallerIdentity"],
   "Resource": "*"},
  {"Sid": "Parameter", "Effect": "Allow", "Action": ["ssm:GetParameter", "ssm:DescribeParameters", "ssm:ListTagsForResource"],
   "Resource": "arn:aws:ssm:${REGION}:${ACCOUNT}:parameter/s4sync/*"},
  {"Sid": "RolesForTheFunction", "Effect": "Allow",
   "Action": ["iam:CreateRole", "iam:DeleteRole", "iam:GetRole", "iam:UpdateRole", "iam:TagRole", "iam:UntagRole",
              "iam:PutRolePolicy", "iam:GetRolePolicy", "iam:DeleteRolePolicy", "iam:ListRolePolicies",
              "iam:AttachRolePolicy", "iam:DetachRolePolicy", "iam:ListAttachedRolePolicies",
              "iam:ListInstanceProfilesForRole", "iam:UpdateAssumeRolePolicy", "iam:PassRole"],
   "Resource": "arn:aws:iam::${ACCOUNT}:role/s4sync-fn-*"}
]}
EOF

if aws iam get-role --role-name s4sync-deploy >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name s4sync-deploy --policy-document file:///tmp/trust.json
  echo "role s4sync-deploy exists, trust policy refreshed"
else
  aws iam create-role --role-name s4sync-deploy --assume-role-policy-document file:///tmp/trust.json \
    --description "GitHub Actions deploy for ${REPO} (main only)" >/dev/null
  echo "role s4sync-deploy created"
fi
aws iam put-role-policy --role-name s4sync-deploy --policy-name s4sync-deploy --policy-document file:///tmp/deploy-policy.json

# 3. Terraform state bucket
if aws s3api head-bucket --bucket "$STATE_BUCKET" 2>/dev/null; then
  echo "state bucket exists"
else
  if [ "$REGION" = "us-east-1" ]; then
    aws s3api create-bucket --bucket "$STATE_BUCKET" >/dev/null
  else
    aws s3api create-bucket --bucket "$STATE_BUCKET" --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
  fi
  echo "state bucket created"
fi
aws s3api put-bucket-versioning --bucket "$STATE_BUCKET" --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket "$STATE_BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-encryption --bucket "$STATE_BUCKET" --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'

echo
echo "Done. Put these two values into GitHub (Settings > Secrets and variables > Actions > Variables):"
echo "  AWS_ROLE_ARN = arn:aws:iam::${ACCOUNT}:role/s4sync-deploy"
echo "  AWS_REGION   = ${REGION}"
echo "They are not secrets; the role only trusts this repository's main branch."
