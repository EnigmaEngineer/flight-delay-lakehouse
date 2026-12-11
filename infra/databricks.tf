resource "azurerm_databricks_workspace" "this" {
  name                = "dbw-flightdelay-${var.environment}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  sku                 = "premium"

  # Unity Catalog, cluster policies and SQL warehouse access control all live behind
  # the premium tier. Standard would build and then refuse most of this project.
  tags = local.tags
}

# The metastore is account level and one per region, so this assigns an existing one
# rather than creating it. Terraform creating a metastore here would fight whatever
# else in the account already has one.
resource "databricks_metastore_assignment" "this" {
  provider     = databricks.account
  workspace_id = azurerm_databricks_workspace.this.workspace_id
  metastore_id = var.metastore_id
}

resource "databricks_storage_credential" "lake" {
  provider = databricks.workspace
  name     = "cred-flightdelay-${var.environment}"

  azure_managed_identity {
    access_connector_id = azurerm_databricks_access_connector.uc.id
  }

  comment = "Managed identity on the access connector. No key material anywhere."

  depends_on = [
    databricks_metastore_assignment.this,
    azurerm_role_assignment.uc_storage,
  ]
}

resource "databricks_external_location" "layer" {
  provider = databricks.workspace
  for_each = toset(local.storage_containers)

  name            = "ext-${var.environment}-${each.value}"
  url             = "abfss://${each.value}@${azurerm_storage_account.lake.name}.dfs.core.windows.net/"
  credential_name = databricks_storage_credential.lake.name

  comment = "One external location per container. Matches the landing layout."
}
