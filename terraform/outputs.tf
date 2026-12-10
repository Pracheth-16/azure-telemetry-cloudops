output "resource_group_name" {
  description = "Name of the resource group."
  value       = azurerm_resource_group.main.name
}

output "resource_group_id" {
  description = "Full Azure resource ID of the resource group."
  value       = azurerm_resource_group.main.id
}

output "location" {
  description = "Region the resources were created in."
  value       = azurerm_resource_group.main.location
}

output "log_analytics_workspace_id" {
  description = "Log Analytics workspace ID, or null when the workspace is disabled."
  value       = try(azurerm_log_analytics_workspace.main[0].id, null)
}
