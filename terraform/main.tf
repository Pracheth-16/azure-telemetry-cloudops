locals {
  name_prefix = "${var.project_name}-${var.environment}"

  # Every resource gets the same tags so cost reports and cleanup can find it.
  common_tags = {
    project     = var.project_name
    environment = var.environment
    owner       = var.owner
    managed_by  = "terraform"
  }

  # Schema shared between the custom Log Analytics table and the DCR stream.
  telemetry_columns = [
    { name = "TimeGenerated", table_type = "dateTime", stream_type = "datetime", description = "UTC timestamp of the device reading" },
    { name = "device_id", table_type = "string", stream_type = "string", description = "Unique IoT device identifier" },
    { name = "site", table_type = "string", stream_type = "string", description = "Deployment site code" },
    { name = "device_type", table_type = "string", stream_type = "string", description = "Hardware device category" },
    { name = "cpu_percent", table_type = "real", stream_type = "real", description = "CPU utilisation percentage" },
    { name = "memory_percent", table_type = "real", stream_type = "real", description = "Memory utilisation percentage" },
    { name = "temperature_c", table_type = "real", stream_type = "real", description = "Device temperature in Celsius" },
    { name = "network_kbps", table_type = "real", stream_type = "real", description = "Network throughput in kbps" },
    { name = "packet_loss_percent", table_type = "real", stream_type = "real", description = "Network packet loss percentage" },
    { name = "status", table_type = "string", stream_type = "string", description = "Self-reported device health status" },
  ]
}

data "azurerm_client_config" "current" {}

# A resource group is a free logical container. Deleting it deletes everything inside.
resource "azurerm_resource_group" "main" {
  name     = "rg-${local.name_prefix}"
  location = var.location
  tags     = local.common_tags
}

# Optional: where Azure Monitor stores logs for KQL queries and alerts.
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

resource "azurerm_log_analytics_workspace_table_custom_log" "device_telemetry" {
  count = var.enable_log_analytics ? 1 : 0

  name              = "DeviceTelemetry_CL"
  workspace_id      = azurerm_log_analytics_workspace.main[0].id
  plan              = "Analytics"
  retention_in_days = var.log_retention_days
  description       = "Simulated and live IoT device telemetry ingested via Azure Monitor Logs Ingestion API."

  dynamic "column" {
    for_each = local.telemetry_columns
    content {
      name        = column.value.name
      type        = column.value.table_type
      description = column.value.description
    }
  }
}

resource "azurerm_monitor_data_collection_endpoint" "main" {
  count = var.enable_log_analytics ? 1 : 0

  name                          = "dce-${local.name_prefix}"
  resource_group_name           = azurerm_resource_group.main.name
  location                      = azurerm_resource_group.main.location
  public_network_access_enabled = true
  description                   = "Logs Ingestion API endpoint for IoT telemetry."
  tags                          = local.common_tags
}

resource "azurerm_monitor_data_collection_rule" "main" {
  count = var.enable_log_analytics ? 1 : 0

  name                        = "dcr-${local.name_prefix}"
  resource_group_name         = azurerm_resource_group.main.name
  location                    = azurerm_resource_group.main.location
  data_collection_endpoint_id = azurerm_monitor_data_collection_endpoint.main[0].id
  description                 = "Routes IoT telemetry from Custom-DeviceTelemetry_CL to DeviceTelemetry_CL."
  tags                        = local.common_tags

  destinations {
    log_analytics {
      workspace_resource_id = azurerm_log_analytics_workspace.main[0].id
      name                  = "log-analytics"
    }
  }

  stream_declaration {
    stream_name = "Custom-DeviceTelemetry_CL"

    dynamic "column" {
      for_each = local.telemetry_columns
      content {
        name = column.value.name
        type = column.value.stream_type
      }
    }
  }

  data_flow {
    streams       = ["Custom-DeviceTelemetry_CL"]
    destinations  = ["log-analytics"]
    transform_kql = "source"
    output_stream = "Custom-DeviceTelemetry_CL"
  }

  depends_on = [azurerm_log_analytics_workspace_table_custom_log.device_telemetry]
}

resource "azurerm_role_assignment" "dcr_metrics_publisher" {
  count = var.enable_log_analytics && var.enable_ingestion_role_assignment ? 1 : 0

  scope                = azurerm_monitor_data_collection_rule.main[0].id
  role_definition_name = "Monitoring Metrics Publisher"
  principal_id         = coalesce(var.ingestion_principal_object_id, data.azurerm_client_config.current.object_id)
}
