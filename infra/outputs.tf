output "workspace_url" {
  description = "Databricks workspace host. The bundle target reads this."
  value       = azurerm_databricks_workspace.this.workspace_url
}

output "storage_account_name" {
  description = "Lake account name. Goes into the abfss paths the landing client builds."
  value       = azurerm_storage_account.lake.name
}

output "deploy_client_id" {
  description = "Client id the GitHub workflow logs in as."
  value       = azuread_application.deploy.client_id
}

output "access_connector_id" {
  description = "Access connector behind the storage credential."
  value       = azurerm_databricks_access_connector.uc.id
}
