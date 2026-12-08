# AWS Bedrock Setup Guide (`ap-south-1`)

## 1. AWS Account Prerequisites

1. An AWS account with permissions to manage **Amazon Bedrock** and **IAM**.
2. Target AWS Region: **`ap-south-1` (Mumbai)**.
3. Model Provider: **Anthropic Claude** via Amazon Bedrock.
4. Proposed Inference Profile: **`in.anthropic.claude-sonnet-5`** (India geographic cross-region inference profile routing across `ap-south-1` and `ap-south-2`).

> **Important:** Availability of `in.anthropic.claude-sonnet-5` depends on AWS Bedrock regional launch status and your account's Anthropic model access approval. Do not silently swap models in code without verifying availability and team approval.

---

## 2. Verify Inference Profile and Model Access

Run the following AWS CLI commands from an authorized admin terminal before enabling `AI_ENABLED=true`:

```bash
# 1. Verify AWS caller identity
aws sts get-caller-identity

# 2. List available inference profiles in ap-south-1 and check for in.anthropic.claude-sonnet-5
aws bedrock list-inference-profiles \
  --region ap-south-1 \
  --query "inferenceProfileSummaries[?contains(inferenceProfileId, 'claude')].[inferenceProfileId,inferenceProfileArn,status,models]" \
  --output table

# 3. Inspect the target inference profile and note the exact underlying foundation model IDs
aws bedrock get-inference-profile \
  --region ap-south-1 \
  --inference-profile-identifier in.anthropic.claude-sonnet-5

# 4. Verify Anthropic foundation models in ap-south-1
aws bedrock list-foundation-models \
  --region ap-south-1 \
  --by-provider Anthropic \
  --query "modelSummaries[].[modelId,modelLifecycle.status,inferenceTypesSupported]" \
  --output table
```

If `in.anthropic.claude-sonnet-5` is not listed or not `ACTIVE` in your AWS account:
1. Check **Amazon Bedrock Console -> Model access** in `ap-south-1` (and `ap-south-2` for India cross-region routing) and request/enable Anthropic Claude access.
2. If AWS lists a different inference profile ID for the approved Claude model in `ap-south-1` (for example, an `apac.*` or `in.*` profile returned by `list-inference-profiles`), update `BEDROCK_MODEL_ID` in the environment configuration after team review.

---

## 3. Least-Privilege IAM Policy

Attach the following least-privilege policy to the backend IAM role. It grants **only** `bedrock:InvokeModel` (Converse API does not require `bedrock:InvokeModelWithResponseStream` because streaming is not enabled) and restricts foundation model invocation using the `bedrock:InferenceProfileArn` condition across `ap-south-1` and `ap-south-2`.

Replace `<ACCOUNT_ID>` with your 12-digit AWS account ID and `<FOUNDATION_MODEL_ID>` with the exact model ID returned by `aws bedrock get-inference-profile` (e.g., `anthropic.claude-sonnet-5-...`).

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "InvokeCorevianIndiaInferenceProfile",
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel"
      ],
      "Resource": "arn:aws:bedrock:ap-south-1:<ACCOUNT_ID>:inference-profile/in.anthropic.claude-sonnet-5"
    },
    {
      "Sid": "InvokeUnderlyingAnthropicModelsViaProfileOnly",
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel"
      ],
      "Resource": [
        "arn:aws:bedrock:ap-south-1::foundation-model/<FOUNDATION_MODEL_ID>",
        "arn:aws:bedrock:ap-south-2::foundation-model/<FOUNDATION_MODEL_ID>"
      ],
      "Condition": {
        "StringEquals": {
          "bedrock:InferenceProfileArn": "arn:aws:bedrock:ap-south-1:<ACCOUNT_ID>:inference-profile/in.anthropic.claude-sonnet-5"
        }
      }
    }
  ]
}
```

> **Security Notes:**
> - Never use `bedrock:*` or `"Resource": "*"`.
> - Do not commit AWS access keys or secret keys to Git.

---

## 4. Hosting-Specific Credential Setup

The backend uses `boto3.client("bedrock-runtime", region_name=AWS_REGION)`, which relies on the standard AWS SDK default credential provider chain.

### Option A: Vercel Serverless (`vercel.json` currently targets `@vercel/python`)
Vercel Serverless Functions do **not** run inside your AWS account and do not have a native AWS IAM instance/execution role. Use **Vercel OIDC Federation with AWS IAM**:
1. Enable OIDC federation in your Vercel project settings (`https://oidc.vercel.com/<TEAM_SLUG>`).
2. Create an **IAM OIDC Identity Provider** in AWS IAM for `https://oidc.vercel.com/<TEAM_SLUG>` with audience `https://vercel.com/<TEAM_SLUG>`.
3. Create an **IAM Role** with a trust policy allowing `sts:AssumeRoleWithWebIdentity` from your Vercel project (`sub` claim scoped to your project/environment) and attach the least-privilege policy from Section 3.
4. Configure the Vercel environment with `AWS_ROLE_ARN` and exchange the Vercel OIDC token (`VERCEL_OIDC_TOKEN`) via STS (`aws_credentials` provider / `AWS_WEB_IDENTITY_TOKEN_FILE`), OR configure an AWS-hosted backend (Option B) if short-lived OIDC integration is not enabled on your Vercel plan.
5. **Avoid** long-lived static `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` keys in production.

### Option B: AWS Compute (EC2, ECS Fargate, AWS Lambda, or AWS App Runner)
1. Attach an **IAM Execution/Instance Role** directly to the EC2 instance profile, ECS Task Role, Lambda Execution Role, or App Runner Instance Role.
2. Attach the Section 3 policy to that role.
3. No AWS keys are needed in environment variables; `boto3` obtains short-lived credentials automatically from IMDSv2 / ECS / Lambda metadata endpoints.

### Option C: Local Development / Staging Demo
Use temporary credentials via **AWS IAM Identity Center (`aws sso login`)** or `aws sts assume-role` in your local shell before starting Flask:

```bash
aws sso login --profile corevian-dev
export AWS_PROFILE=corevian-dev
export AWS_REGION=ap-south-1
```

---

## 5. Backend Environment Variables

Add to `.env` (never commit `.env`):

```env
AI_ENABLED=false
AWS_REGION=ap-south-1
BEDROCK_MODEL_ID=in.anthropic.claude-sonnet-5
AI_MAX_TOKENS=2048
AI_TEMPERATURE=0.2
AI_MAX_TOOL_ROUNDS=5
AI_MAX_HISTORY_MESSAGES=20
AI_MAX_RESULT_RECORDS=25
AI_READ_ONLY=true
AI_LOG_TOOL_USAGE=true
AI_MAX_INPUT_LENGTH=2000
AI_BEDROCK_CONNECT_TIMEOUT=5
AI_BEDROCK_READ_TIMEOUT=90
AI_BEDROCK_MAX_ATTEMPTS=3
AI_RETENTION_DAYS=90
AI_RATE_LIMIT_PER_MINUTE=30
```

> **Note for Vercel Serverless:** Adjust `AI_BEDROCK_READ_TIMEOUT` if your Vercel plan function timeout is shorter than 90s (e.g., 50s on Pro).

---

## 6. Smoke-Test Command (AWS CLI & Python)

```bash
# AWS CLI Converse smoke test
aws bedrock-runtime converse \
  --region ap-south-1 \
  --model-id in.anthropic.claude-sonnet-5 \
  --messages '[{"role":"user","content":[{"text":"Reply with OK."}]}]'
```

```python
# Python boto3 smoke test
from ai.bedrock_client import BedrockService
from ai.config import get_ai_config

svc = BedrockService(config=get_ai_config())
resp, ms = svc.converse(
    messages=[{"role": "user", "content": [{"text": "Reply with OK."}]}],
    system_prompt="You are a concise assistant.",
)
print(ms, resp["output"]["message"]["content"])
```

---

## 7. Troubleshooting

| Error Code Returned by Backend | Cause | Resolution |
|---|---|---|
| `BEDROCK_CREDENTIALS_MISSING` | No AWS credentials in environment/IAM role | Configure IAM role, OIDC federation, or `aws sso login` |
| `BEDROCK_ACCESS_DENIED` | IAM role lacks `bedrock:InvokeModel` or missing `InferenceProfileArn` condition | Apply the Section 3 IAM policy for `ap-south-1` and `ap-south-2` |
| `BEDROCK_INVALID_MODEL` / `BEDROCK_MODEL_UNAVAILABLE` | `BEDROCK_MODEL_ID` is incorrect or model access is not enabled | Verify via `aws bedrock list-inference-profiles --region ap-south-1` |
| `BEDROCK_THROTTLED` | Account Bedrock quota exceeded | Retry or request quota increase in `ap-south-1` |
| `BEDROCK_TIMEOUT` | Model latency exceeded `AI_BEDROCK_READ_TIMEOUT` | Increase `AI_BEDROCK_READ_TIMEOUT` or narrow query |
