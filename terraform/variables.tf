variable "subscription_id" {
  description = "Azure subscription ID. Leave null to use the ARM_SUBSCRIPTION_ID environment variable."
  type        = string
  default     = null
  sensitive   = true
}

variable "project_name" {
  description = "Short project name used in resource names."
  type        = string
  default     = "telemetry"

  validation {
    condition     = can(regex("^[a-z0-9-]{3,20}$", var.project_name))
    error_message = "project_name must be 3-20 characters: lowercase letters, digits and hyphens."
  }
}

variable "environment" {
  description = "Deployment environment."
  type        = string

  validation {
    condition     = contains(["dev", "prod"], var.environment)
    error_message = "environment must be dev or prod."
  }
}

variable "location" {
  description = "Azure region. Azure for Students only allows certain regions per subscription; check Policy > Assignments > 'Allowed resource deployment regions'."
  type        = string
}

variable "owner" {
  description = "Who to contact about these resources (tag value)."
  type        = string
  default     = "cloudops-student"
}

variable "enable_log_analytics" {
  description = "Create a Log Analytics workspace. Off by default: ingestion is billed per GB beyond the monthly free allowance."
  type        = bool
  default     = false
}

variable "log_retention_days" {
  description = "Log Analytics retention in days (31 days are included in the ingestion price)."
  type        = number
  default     = 30

  validation {
    condition     = var.log_retention_days >= 30 && var.log_retention_days <= 730
    error_message = "log_retention_days must be between 30 and 730."
  }
}

variable "log_daily_quota_gb" {
  description = "Daily ingestion cap for Log Analytics in GB, a guard against surprise charges (-1 means no cap)."
  type        = number
  default     = 0.1
}

variable "enable_ingestion_role_assignment" {
  description = "Assign 'Monitoring Metrics Publisher' on the Data Collection Rule so the caller can post telemetry via the Logs Ingestion API."
  type        = bool
  default     = true
}

variable "ingestion_principal_object_id" {
  description = "Optional Entra ID object ID to grant 'Monitoring Metrics Publisher' on the DCR. Leave null to use the current Terraform caller."
  type        = string
  default     = null
}
