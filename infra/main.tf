locals {
  # The landing client reads this same file. One source for the container names, so a
  # container added here cannot go missing on the other side.
  storage_containers = jsondecode(file("${path.module}/../config/containers.json"))

  suffix = "${var.environment}${random_string.suffix.result}"
  tags = {
    project     = "flight-delay-lakehouse"
    environment = var.environment
    managed_by  = "terraform"
  }
}

resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
  numeric = true
}

resource "azurerm_resource_group" "this" {
  name     = "rg-flightdelay-${var.environment}"
  location = var.location
  tags     = local.tags
}
