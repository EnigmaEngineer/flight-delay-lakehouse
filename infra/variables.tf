variable "subscription_id" {
  description = "Azure subscription that holds every resource here."
  type        = string
}

variable "tenant_id" {
  description = "Entra tenant for the subscription and the service principal."
  type        = string
}

variable "databricks_account_id" {
  description = "Databricks account id. Needed for the metastore assignment."
  type        = string
}

variable "metastore_id" {
  description = "Existing Unity Catalog metastore to assign this workspace to."
  type        = string
}

variable "environment" {
  description = "Short environment name. Goes into every resource name."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[a-z0-9]{2,8}$", var.environment))
    error_message = "environment must be 2 to 8 lowercase letters or digits."
  }
}

variable "location" {
  description = "Azure region."
  type        = string
  default     = "eastus2"
}

variable "monthly_budget_usd" {
  description = "Monthly spend that triggers the alert. Not a cap, because Azure has no cap."
  type        = number
  default     = 50
}

variable "budget_alert_emails" {
  description = "Who hears about the budget. An empty list means nobody hears about it."
  type        = list(string)
  default     = []
}
