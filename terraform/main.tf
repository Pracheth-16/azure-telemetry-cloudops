locals {
  name_prefix = "${var.project_name}-${var.environment}"

  # Every resource gets the same tags so cost reports and cleanup can find it.
  common_tags = {
    project     = var.project_name
    environment = var.environment
    owner       = var.owner
    managed_by  = "terraform"
  }
}

# A resource group is a free logical container. Deleting it deletes everything inside.
resource "azurerm_resource_group" "main" {
  name     = "rg-${local.name_prefix}"
  location = var.location
  tags     = local.common_tags
}

# Optional: where Azure Monitor would store logs for KQL queries and alerts.
# count = 0 means Terraform creates nothing unless enable_log_analytics = true.
resource "azurerm_log_analytics_workspace" "main" {
  count = var.enable_log_analytics ? 1 : 0

  name                = "log-${local.name_prefix}"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "PerGB2018"
  retention_in_days   = var.log_retention_days
  daily_quota_gb      = var.log_daily_quota_gb
  tags                = local.common_tags
}
