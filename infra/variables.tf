variable "region" {
  description = "AWS region (the deploy workflow passes the repository variable AWS_REGION)"
  type        = string
}

variable "schedule" {
  description = "How often the sync runs (EventBridge Scheduler expression)"
  type        = string
  default     = "rate(6 hours)"
}

variable "raw_retention_days" {
  description = "How long raw SAP pages are kept in S3"
  type        = number
  default     = 90
}

variable "entities" {
  description = "Entities the scheduled run syncs, comma-separated (business_partner, sales_order)"
  type        = string
  default     = "business_partner"
}
