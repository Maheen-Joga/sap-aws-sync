output "function_name" { value = aws_lambda_function.sync.function_name }
output "bucket" { value = aws_s3_bucket.data.id }
output "table" { value = aws_dynamodb_table.records.name }
