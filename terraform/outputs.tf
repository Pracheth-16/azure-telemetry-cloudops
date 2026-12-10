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
  description = "Log Analytics workspace resource ID, or null when the workspace is disabled."
  value       = try(azurerm_log_analytics_workspace.main[0].id, null)
}

output "log_analytics_workspace_customer_id" {
  description = "Log Analytics workspace GUID (customer ID) used for KQL queries."
  value       = try(azurerm_log_analytics_workspace.main[0].workspace_id, null)
}

output "data_collection_endpoint_id" {
  description = "Data Collection Endpoint resource ID, or null when disabled."
  value       = try(azurerm_monitor_data_collection_endpoint.main[0].id, null)
}

output "logs_ingestion_endpoint" {
  description = "HTTPS endpoint for the Azure Monitor Logs Ingestion API."
  value       = try(azurerm_monitor_data_collection_endpoint.main[0].logs_ingestion_endpoint, null)
}

output "data_collection_rule_id" {
  description = "Data Collection Rule resource ID, or null when disabled."
  value       = try(azurerm_monitor_data_collection_rule.main[0].id, null)
}

output "data_collection_rule_immutable_id" {
  description = "Data Collection Rule immutable ID (dcr-...) used in ingestion requests."
  value       = try(azurerm_monitor_data_collection_rule.main[0].immutable_id, null)
}

output "custom_table_name" {
  description = "Log Analytics custom table name."
  value       = try(azurerm_log_analytics_workspace_table_custom_log.device_telemetry[0].name, null)
}

output "dcr_stream_name" {
  description = "Data Collection Rule input stream name."
  value       = var.enable_log_analytics ? "Custom-DeviceTelemetry_CL" : null
}
