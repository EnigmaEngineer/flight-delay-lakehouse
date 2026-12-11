# Two identities with different jobs.
#
# The access connector is the one Unity Catalog uses to reach storage. It is a managed
# identity so no secret exists for it at all.
#
# The deploy service principal is the one GitHub Actions authenticates as. It holds a
# federated credential rather than a client secret, so a leaked repository variable is
# not a way into the subscription.

resource "azurerm_databricks_access_connector" "uc" {
  name                = "dbac-flightdelay-${var.environment}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}

resource "azurerm_role_assignment" "uc_storage" {
  scope                = azurerm_storage_account.lake.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_databricks_access_connector.uc.identity[0].principal_id
}

resource "azuread_application" "deploy" {
  display_name     = "flightdelay-deploy-${var.environment}"
  sign_in_audience = "AzureADMyOrg"
}

resource "azuread_service_principal" "deploy" {
  client_id = azuread_application.deploy.client_id
}

# TODO(syed): this federated credential is what makes the OIDC login in
# .github/workflows/infra.yml work, and it cannot be created until a subscription and
# a tenant exist. The subject below has to match the repository and the environment
# GitHub sends, so a mismatch here reads as a login failure rather than as a
# configuration error. Nothing in cloud-ids has been filled in yet.
resource "azuread_application_federated_identity_credential" "deploy_github" {
  application_id = azuread_application.deploy.id
  display_name   = "github-main"
  audiences      = ["api://AzureADTokenExchange"]
  issuer         = "https://token.actions.githubusercontent.com"
  subject        = "repo:EnigmaEngineer/flight-delay-lakehouse:ref:refs/heads/main"
}

resource "azurerm_role_assignment" "deploy_rg" {
  scope                = azurerm_resource_group.this.id
  role_definition_name = "Contributor"
  principal_id         = azuread_service_principal.deploy.object_id
}
