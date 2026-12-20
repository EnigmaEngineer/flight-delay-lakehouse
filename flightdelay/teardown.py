"""The order a teardown has to happen in, and what each step leaves if it is skipped.

Declared, never executed. There is no subscription and no workspace, which is the
position infra/ has been in from the start.

The reason this is a module with a check behind it rather than a paragraph in the README
is that `terraform destroy` does not tear this project down, and the gap is the kind that
costs money quietly.

Two things Terraform never created:

- **The catalog and its schemas.** The metastore is assigned rather than created, because
  there is one per region per account. `flightdelay`, its three schemas, its tables and
  its managed table data were made by DDL and by the pipeline, so none of them is in the
  state file and `terraform destroy` walks straight past all of it.
- **The groups the grants are written against.** They are account level objects and the
  configuration only references them.

And one ordering trap. Unity Catalog deletes managed table data through the access
connector's identity. Destroy the connector or its role assignment first and the catalog
can no longer reach storage, so dropping it afterwards removes the metadata and strands
the bytes in a storage account that Terraform is also about to delete. Deleting the
storage account does get rid of them, so the money stops either way. What is left is a
metastore holding dead external locations and a credential pointing at an identity that
no longer exists, which the next project in the same region inherits.

So the catalog goes first and the infrastructure second.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    order: int
    tool: str
    what: str
    #: Every Terraform address or catalog object this step removes. The coverage check
    #: in tests/test_teardown.py reads these against the configuration, so a resource
    #: added later and not named here fails rather than being quietly left running.
    removes: tuple[str, ...]
    if_skipped: str


STEPS = (
    Step(
        order=1,
        tool="SQL against the workspace",
        what="Drop the catalog and everything under it.",
        removes=(
            "flightdelay",
            "flightdelay.gold",
            "flightdelay.silver",
            "flightdelay.quarantine",
        ),
        if_skipped=(
            "terraform destroy does not touch any of it. The catalog outlives the "
            "workspace and the next assignment of the same metastore inherits it."
        ),
    ),
    Step(
        order=2,
        tool="SQL against the account",
        what="Drop the four groups the grants are written against.",
        removes=(
            "flightdelay_analyst",
            "flightdelay_carrier_analyst",
            "flightdelay_engineer",
            "flightdelay_dashboard_sp",
        ),
        if_skipped=(
            "Account level groups survive every workspace. Harmless until one is "
            "reused with the same name and inherits grants nobody wrote."
        ),
    ),
    Step(
        order=3,
        tool="terraform destroy",
        what="Destroy the estate, newest dependency first, which Terraform orders itself.",
        removes=(
            "databricks_external_location.layer",
            "databricks_storage_credential.lake",
            "databricks_metastore_assignment.this",
            "azurerm_databricks_workspace.this",
            "azurerm_role_assignment.uc_storage",
            "azurerm_databricks_access_connector.uc",
            "azurerm_storage_container.layer",
            "azurerm_storage_account.lake",
            "azurerm_monitor_action_group.budget",
            "azurerm_consumption_budget_resource_group.this",
            "azuread_application_federated_identity_credential.deploy_github",
            "azuread_service_principal.deploy",
            "azuread_application.deploy",
            "azurerm_role_assignment.deploy_rg",
            "random_string.suffix",
            "azurerm_resource_group.this",
        ),
        if_skipped="Everything keeps billing. This is the step that stops spend.",
    ),
    Step(
        order=4,
        tool="by hand, in the portal",
        what="Confirm the resource group is gone and the budget alert with it.",
        removes=(),
        if_skipped=(
            "A failed destroy leaves a partial estate and the budget alert is the only "
            "tripwire. Azure has no spending cap, so a half destroyed estate with no "
            "alert on it is the worst state available."
        ),
    ),
)


def ordered() -> tuple[Step, ...]:
    return tuple(sorted(STEPS, key=lambda s: s.order))


def covered() -> set[str]:
    """Everything the declared teardown removes."""
    return {name for step in STEPS for name in step.removes}


def catalog_before_infrastructure() -> bool:
    """The ordering claim, as something a test can read.

    True when every step naming a catalog object runs before every step that destroys
    the access connector or its role assignment.
    """
    connector = {"azurerm_databricks_access_connector.uc", "azurerm_role_assignment.uc_storage"}
    catalog_steps = [s.order for s in STEPS if any("flightdelay" in r for r in s.removes)]
    connector_steps = [s.order for s in STEPS if connector & set(s.removes)]
    if not catalog_steps or not connector_steps:
        return False
    return max(catalog_steps) < min(connector_steps)
