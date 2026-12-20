"""Grades the declared teardown against the configuration it claims to cover.

Nothing here runs a teardown. What it checks is that the declaration has not drifted
from infra/*.tf and flightdelay/unity_catalog.py, because a resource added without a
teardown step is a resource that keeps billing after somebody believes they are done.
"""

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from flightdelay import teardown, unity_catalog as uc  # noqa: E402

RESOURCE = re.compile(r'^resource\s+"([^"]+)"\s+"([^"]+)"', re.MULTILINE)


def terraform_addresses() -> set[str]:
    found = set()
    for tf in sorted((REPO / "infra").glob("*.tf")):
        for kind, name in RESOURCE.findall(tf.read_text(encoding="utf-8")):
            found.add(f"{kind}.{name}")
    return found


def test_the_configuration_has_resources_to_tear_down():
    """If the regex stops matching, every coverage check below passes vacuously."""
    addresses = terraform_addresses()
    assert len(addresses) >= 15, addresses
    assert "azurerm_resource_group.this" in addresses


def test_every_terraform_resource_has_a_teardown_step():
    missing = terraform_addresses() - teardown.covered()
    assert missing == set(), f"no teardown step removes: {sorted(missing)}"


def test_the_teardown_names_nothing_the_configuration_does_not_declare():
    """The other direction. A step naming a resource that no longer exists reads as
    coverage and removes nothing."""
    tf_like = {n for n in teardown.covered() if "." in n and not n.startswith("flightdelay")}
    stale = tf_like - terraform_addresses()
    assert stale == set(), f"teardown names resources that are gone: {sorted(stale)}"


def test_every_catalog_schema_has_a_teardown_step():
    covered = teardown.covered()
    assert uc.CATALOG in covered
    for schema in uc.SCHEMAS:
        assert f"{uc.CATALOG}.{schema}" in covered, f"{schema} is not dropped"


def test_every_granted_principal_has_a_teardown_step():
    covered = teardown.covered()
    for principal in uc.PRINCIPALS:
        assert principal in covered, f"{principal} outlives the teardown"


def test_the_catalog_is_dropped_before_the_connector_is_destroyed():
    """The ordering trap. Unity Catalog deletes managed table data through the access
    connector's identity, so destroying the connector first strands the metadata."""
    assert teardown.catalog_before_infrastructure()


def test_terraform_destroy_is_not_the_first_step():
    """It is the step that stops spend and it is not the step that runs first, which is
    the whole reason this module exists."""
    first = teardown.ordered()[0]
    assert first.tool != "terraform destroy"
    assert "catalog" in first.what.lower()


def test_the_steps_are_ordered_without_a_tie():
    orders = [s.order for s in teardown.ordered()]
    assert orders == sorted(orders)
    assert len(set(orders)) == len(orders), "two steps share an order"


def test_every_step_says_what_skipping_it_costs():
    for step in teardown.STEPS:
        assert step.if_skipped.strip(), f"step {step.order} does not say what it costs"
        assert len(step.if_skipped) > 30


def test_the_step_that_stops_spend_says_so():
    spend = [s for s in teardown.STEPS if "billing" in s.if_skipped]
    assert len(spend) == 1
    assert spend[0].tool == "terraform destroy"


def test_no_state_file_exists_so_nothing_has_been_applied():
    """The claim the README makes, checked rather than asserted in prose."""
    assert not list((REPO / "infra").glob("*.tfstate"))
    assert not list((REPO / "infra").glob("*.tfstate.*"))
