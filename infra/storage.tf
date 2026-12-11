# ADLS Gen2 is a storage account with the hierarchical namespace turned on. Without
# that flag the account still accepts abfss paths and a directory rename stops being
# atomic, which is the part that matters to a job writing Delta.
resource "azurerm_storage_account" "lake" {
  name                = "stflightdelay${local.suffix}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location

  account_tier             = "Standard"
  account_replication_type = "LRS"
  account_kind             = "StorageV2"
  is_hns_enabled           = true

  # Unity Catalog reaches this through a managed identity. Keys would be a second way
  # in that nothing needs and nobody rotates.
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  min_tls_version                 = "TLS1_2"

  tags = local.tags
}

resource "azurerm_storage_container" "layer" {
  for_each = toset(local.storage_containers)

  name                  = each.value
  storage_account_id    = azurerm_storage_account.lake.id
  container_access_type = "private"
}
