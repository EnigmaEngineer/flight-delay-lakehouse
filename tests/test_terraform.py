"""Joins the storage layout to the Terraform that has to build it.

The container names live in a Python module and in an HCL variable file. Nothing
joins two tools by itself, so a container added in one place and forgotten in the
other would land data at a path the external locations do not cover. That failure
shows up as a permission error on a cluster weeks later.

These read the configuration as text. terraform validate is the thing that grades
the HCL and it runs in CI. What text can answer is whether the two tools agree.
"""

import json
import re
from pathlib import Path

import pytest

from flightdelay import adls_layout

REPO = Path(__file__).resolve().parents[1]
INFRA = REPO / "infra"


def tf_text(name: str) -> str:
    return (INFRA / name).read_text(encoding="utf-8")


def all_tf_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(INFRA.glob("*.tf")))


def test_both_tools_read_the_container_list_from_one_file():
    """The Terraform decodes the same JSON the landing client imports.

    Asserted on the expression rather than on a list of names, because a list here
    would be the second copy this is meant to remove.
    """
    text = tf_text("main.tf")
    assert 'jsondecode(file("${path.module}/../config/containers.json"))' in text
    assert adls_layout.CONTAINER_CONFIG.is_file()
    assert list(adls_layout.CONTAINERS) == json.loads(
        adls_layout.CONTAINER_CONFIG.read_text(encoding="utf-8")
    )


def test_no_tf_file_restates_the_container_names():
    """A hard coded container name in the configuration is a third source."""
    text = all_tf_text()
    for name in adls_layout.CONTAINERS:
        assert f'"{name}"' not in text, f"{name} is written out in the configuration"


def test_every_container_gets_an_external_location():
    """One external location per container, built by for_each over the same variable.

    Asserted on the variable rather than on a list of names, because a literal list
    here would be a third copy of the same thing and a third place to forget.
    """
    text = tf_text("databricks.tf")
    block = re.search(r'resource "databricks_external_location" "layer" \{(.*?)\n\}', text, re.S)
    assert block, "no external location resource"
    assert "for_each = toset(local.storage_containers)" in block.group(1)


def test_every_container_gets_a_storage_container():
    text = tf_text("storage.tf")
    block = re.search(r'resource "azurerm_storage_container" "layer" \{(.*?)\n\}', text, re.S)
    assert block, "no storage container resource"
    assert "for_each = toset(local.storage_containers)" in block.group(1)


def test_the_external_location_url_matches_what_the_layout_module_builds():
    """The abfss form is written in two places and nothing joins them.

    databricks.tf interpolates the url for each external location and the layout
    module builds the same string for the landing client. A convention that drifts
    here puts the landed key outside every external location, which a cluster
    reports as a permission problem rather than as a path problem.
    """
    text = tf_text("databricks.tf")
    template = re.search(r'url\s*=\s*"([^"]+)"', text)
    assert template, "the external location declares no url"

    # Substitute the two interpolations Terraform resolves at apply time.
    resolved = (
        template.group(1)
        .replace("${each.value}", "raw")
        .replace("${azurerm_storage_account.lake.name}", "stexample")
    )
    built = adls_layout.LandedPath("raw", "").as_abfss("stexample")
    assert resolved == built


def test_the_lake_account_has_the_hierarchical_namespace_on():
    """Without this flag the account is blob storage that accepts abfss paths.

    A directory rename stops being atomic, which is what a Delta write depends on.
    """
    assert re.search(r"is_hns_enabled\s*=\s*true", tf_text("storage.tf"))


def test_the_lake_account_refuses_shared_keys():
    assert re.search(r"shared_access_key_enabled\s*=\s*false", tf_text("storage.tf"))


def test_the_deploy_identity_has_no_client_secret():
    """A password resource here would defeat the point of the federated credential."""
    text = all_tf_text()
    assert "azuread_application_federated_identity_credential" in text
    assert "azuread_application_password" not in text
    assert "azuread_service_principal_password" not in text


def test_the_federated_subject_names_this_repository_and_branch():
    """GitHub sends a subject built from the repository and the ref.

    A mismatch here fails at the login step with a message about the credential not
    being found, which reads as a missing credential rather than a wrong one.
    """
    text = tf_text("identity.tf")
    subject = re.search(r'subject\s*=\s*"([^"]+)"', text)
    assert subject
    assert subject.group(1) == "repo:EnigmaEngineer/flight-delay-lakehouse:ref:refs/heads/main"


def test_the_workspace_is_premium_because_unity_catalog_needs_it():
    assert re.search(r'sku\s*=\s*"premium"', tf_text("databricks.tf"))


def test_the_metastore_is_assigned_and_not_created():
    """One metastore per region per account, so creating one here would fight it."""
    text = tf_text("databricks.tf")
    assert "databricks_metastore_assignment" in text
    assert 'resource "databricks_metastore"' not in text


def test_the_storage_credential_waits_for_the_role_assignment():
    """Without the dependency the credential is created before it can read anything.

    Terraform sees no reference between the two, so it would order them either way
    and the failure would be intermittent.
    """
    block = re.search(
        r'resource "databricks_storage_credential" "lake" \{(.*?)\n\}\n',
        tf_text("databricks.tf"),
        re.S,
    )
    assert block
    assert "azurerm_role_assignment.uc_storage" in block.group(1)


def test_a_budget_exists_and_alerts_below_the_full_amount():
    """An alert at full spend arrives after the money is gone."""
    text = tf_text("budget.tf")
    assert "azurerm_consumption_budget_resource_group" in text
    thresholds = [int(t) for t in re.findall(r"threshold\s*=\s*(\d+)", text)]
    assert thresholds, "the budget declares no thresholds"
    assert min(thresholds) < 100


@pytest.mark.parametrize("name", ["subscription_id", "tenant_id", "databricks_account_id", "metastore_id"])
def test_the_identifiers_have_no_default(name):
    """A default here would let an apply run against the wrong subscription quietly."""
    text = tf_text("variables.tf")
    block = re.search(r'variable "%s" \{(.*?)\n\}' % name, text, re.S)
    assert block, f"{name} is not declared"
    assert "default" not in block.group(1)


def test_the_provider_lock_is_committed():
    """It records which provider versions the configuration was actually checked
    against. On a provider that moves schema shape between minors that file is the
    only evidence of what validate was reading."""
    lock = INFRA / ".terraform.lock.hcl"
    assert lock.is_file()
    text = lock.read_text(encoding="utf-8")
    for provider in ("azurerm", "azuread", "databricks", "random"):
        assert provider in text


def test_every_declared_provider_appears_in_the_lock():
    """A provider added to the configuration and never locked means CI installs
    whatever is newest, which is not what validate ran against here."""
    declared = set(re.findall(r'source\s*=\s*"hashicorp/(\w+)"', tf_text("providers.tf")))
    declared |= set(re.findall(r'source\s*=\s*"databricks/(\w+)"', tf_text("providers.tf")))
    lock = (INFRA / ".terraform.lock.hcl").read_text(encoding="utf-8")
    locked = set(re.findall(r'provider "registry\.terraform\.io/[^/]+/(\w+)"', lock))
    assert declared == locked
