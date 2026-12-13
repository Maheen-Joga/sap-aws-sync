# sap-aws-sync infrastructure. Everything is named s4sync-*, which is all the
# GitHub deploy role (deploy/bootstrap.sh) is allowed to manage.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 5.80" }
    archive = { source = "hashicorp/archive", version = "~> 2.7" }
  }
  # bucket is passed at init time: -backend-config="bucket=s4sync-tfstate-<account>"
  backend "s3" {
    key          = "s4sync.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "sap-aws-sync", managed_by = "terraform" }
  }
}

data "aws_caller_identity" "me" {}

locals {
  account   = data.aws_caller_identity.me.account_id
  bucket    = "s4sync-data-${local.account}"
  function  = "s4sync-sync"
  key_param = "/s4sync/sap_api_key"
}

# ---------------------------------------------------------------- storage

resource "aws_s3_bucket" "data" {
  bucket = local.bucket
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  bucket = aws_s3_bucket.data.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "data" {
  bucket = aws_s3_bucket.data.id
  rule {
    id     = "expire-raw-pages"
    status = "Enabled"
    filter { prefix = "raw/" }
    expiration { days = var.raw_retention_days }
  }
}

resource "aws_dynamodb_table" "records" {
  name         = "s4sync-records"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  attribute {
    name = "pk"
    type = "S"
  }
  point_in_time_recovery { enabled = false }
}

# ---------------------------------------------------------------- function

locals {
  # Only the modules the function needs, packed under s4sync/ so the handler
  # path s4sync.handler.lambda_handler resolves. boto3 comes with the runtime.
  code_files = setsubtract(fileset("${path.module}/../s4sync", "*.py"), ["cli.py", "__main__.py", "simulate.py"])
}

data "archive_file" "code" {
  type        = "zip"
  output_path = "${path.module}/build/s4sync.zip"
  dynamic "source" {
    for_each = local.code_files
    content {
      content  = file("${path.module}/../s4sync/${source.value}")
      filename = "s4sync/${source.value}"
    }
  }
}

resource "aws_iam_role" "fn" {
  name = "s4sync-fn-sync"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "fn" {
  name = "s4sync-fn-sync"
  role = aws_iam_role.fn.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"],
      Resource = "${aws_cloudwatch_log_group.fn.arn}:*" },
      { Effect = "Allow", Action = ["s3:PutObject"], Resource = "${aws_s3_bucket.data.arn}/*" },
      { Effect = "Allow", Action = ["dynamodb:PutItem", "dynamodb:GetItem"], Resource = aws_dynamodb_table.records.arn },
      { Effect = "Allow", Action = ["ssm:GetParameter"],
      Resource = "arn:aws:ssm:${var.region}:${local.account}:parameter${local.key_param}" },
    ]
  })
}

resource "aws_cloudwatch_log_group" "fn" {
  name              = "/aws/lambda/${local.function}"
  retention_in_days = 14
}

resource "aws_lambda_function" "sync" {
  function_name    = local.function
  role             = aws_iam_role.fn.arn
  runtime          = "python3.12"
  handler          = "s4sync.handler.lambda_handler"
  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256
  timeout          = 600
  memory_size      = 256
  environment {
    variables = {
      S4SYNC_BUCKET    = aws_s3_bucket.data.id
      S4SYNC_TABLE     = aws_dynamodb_table.records.name
      S4SYNC_KEY_PARAM = local.key_param
      S4SYNC_ENTITY    = "business_partner"
    }
  }
  depends_on = [aws_cloudwatch_log_group.fn, aws_iam_role_policy.fn]
}

# ---------------------------------------------------------------- schedule

resource "aws_iam_role" "scheduler" {
  name = "s4sync-fn-scheduler"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "scheduler.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  name = "s4sync-fn-scheduler"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.sync.arn }]
  })
}

resource "aws_scheduler_schedule" "sync" {
  name                = "s4sync-sync"
  schedule_expression = var.schedule
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.sync.arn
    role_arn = aws_iam_role.scheduler.arn
    retry_policy {
      maximum_retry_attempts = 0 # the next scheduled run retries; the watermark has not moved
    }
  }
}

# ---------------------------------------------------------------- alarm

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "s4sync-sync-errors"
  alarm_description   = "A scheduled SAP sync run failed (see /aws/lambda/s4sync-sync)."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.sync.function_name }
  statistic           = "Sum"
  period              = 21600
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
