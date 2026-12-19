"""Grading databricks.yml against the declarations and against the things it decides.

WHY THESE CHECKS EXIST RATHER THAN JUST RUNNING THE CLI. `databricks bundle validate`
cannot run here. It resolves authentication before it reports anything about the bundle
and there is no workspace to authenticate against, so it stops at a DNS lookup for a
placeholder host. The GitHub Actions workflow runs it, and until a workspace exists that
job fails at the login step the same way the Terraform one does.

WHAT THE CLI'S OWN SCHEMA DOES NOT CATCH. The CLI will emit its JSON schema with
`databricks bundle schema`, and that schema was run against this file on 2026-12-19 with
jsonschema. It reported no errors, and it also reported no errors for two documents it
should have refused:

- `mode: produciton`, misspelled. `config.Mode` in the published schema is
  `{"type": "string"}` with no enumeration, so the one field that decides whether a
  production deploy behaves like production is unconstrained.
- A bundle with the whole `bundle` block deleted. Nothing at the top level is required.

So the schema catches a wrong type and an unknown key and does not catch a wrong value.
The checks below are the ones that cover the wrong values, and that is why they are
assertions here rather than a note saying the CLI validates it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from flightdelay import adls_layout  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BUNDLE_PATH = ROOT / "databricks.yml"

#: The only two modes the CLI acts on. Not from the schema, because the schema does not
#: constrain this field. From the CLI's documented behaviour.
MODES = ("development", "production")


@pytest.fixture(scope="module")
def bundle():
    return yaml.safe_load(BUNDLE_PATH.read_text(encoding="utf-8"))


def test_the_bundle_block_is_there_and_named(bundle):
    """The schema does not require it. See the module docstring."""
    assert bundle["bundle"]["name"] == "flight-delay-lakehouse"


def test_every_target_mode_is_one_the_cli_acts_on(bundle):
    """The misspelling the published schema lets through.

    A target whose mode is not one of these two does not fail. It deploys without the
    behaviour the mode was meant to select, which for prod means development semantics
    on a production deploy.
    """
    for name, target in bundle["targets"].items():
        assert target["mode"] in MODES, f"{name} has mode {target['mode']!r}"


def test_prod_is_production_and_dev_is_development(bundle):
    assert bundle["targets"]["prod"]["mode"] == "production"
    assert bundle["targets"]["dev"]["mode"] == "development"


def test_only_one_target_is_the_default_and_it_is_not_prod(bundle):
    """A bare `bundle deploy` with no target picks the default.

    If prod were the default then forgetting `-t dev` deploys to production, and the
    failure is silent because the command succeeds.
    """
    defaults = [name for name, t in bundle["targets"].items() if t.get("default")]
    assert defaults == ["dev"]


def test_prod_deploys_as_a_service_principal_rather_than_the_person_who_triggered_it(bundle):
    run_as = bundle["targets"]["prod"]["run_as"]
    assert "service_principal_name" in run_as
    assert "user_name" not in run_as


def test_prod_puts_the_bundle_root_outside_a_user_home(bundle):
    root = bundle["targets"]["prod"]["workspace"]["root_path"]
    assert not root.startswith("/Users/")


def test_the_pipeline_does_not_set_development_itself(bundle):
    """The override that would undo the target mode.

    `development` on the pipeline resource wins over the mode the target selects, so a
    production target carrying a pipeline with `development: false` is fine and one
    carrying `development: true` is a production deploy in development mode. Leaving the
    key out entirely is the only shape where the mode is the single source of it.
    """
    pipeline = bundle["resources"]["pipelines"]["flight_delay_silver"]
    assert "development" not in pipeline


def test_the_pipeline_library_path_is_the_module_that_is_committed(bundle):
    pipeline = bundle["resources"]["pipelines"]["flight_delay_silver"]
    paths = [lib["file"]["path"] for lib in pipeline["libraries"]]
    assert paths == ["pipelines/flight_delay_silver.py"]
    for path in paths:
        assert (ROOT / path).is_file(), f"{path} is declared and not committed"


def test_the_landing_root_names_a_container_the_layout_declares(bundle):
    """The bundle and the storage layout have to agree on the container names.

    adls_layout and config/containers.json are already compared by the Terraform test.
    This is the third place a container name appears and it is the one a deploy reads.
    """
    root = bundle["variables"]["landing_root"]["default"]
    container = root.split("://", 1)[1].split("@", 1)[0]
    assert container in adls_layout.CONTAINERS


def test_the_gold_job_runs_the_pipeline_between_landing_and_gold(bundle):
    """Order matters and a bundle expresses it as a dependency rather than a sequence.

    Tasks in the list are not ordered by position. A gold task with no dependency on
    the pipeline runs at the same time as it and builds gold from the previous month's
    silver, which is a wrong answer rather than a failure.
    """
    tasks = {t["task_key"]: t for t in bundle["resources"]["jobs"]["build_gold"]["tasks"]}
    assert set(tasks) == {"land_month", "silver", "gold"}
    assert [d["task_key"] for d in tasks["silver"]["depends_on"]] == ["land_month"]
    assert [d["task_key"] for d in tasks["gold"]["depends_on"]] == ["silver"]


def test_the_silver_task_points_at_the_pipeline_in_this_bundle(bundle):
    """A literal pipeline id here would pin the job to one workspace's pipeline."""
    task = next(
        t
        for t in bundle["resources"]["jobs"]["build_gold"]["tasks"]
        if t["task_key"] == "silver"
    )
    assert (
        task["pipeline_task"]["pipeline_id"]
        == "${resources.pipelines.flight_delay_silver.id}"
    )


def test_the_replay_job_has_no_schedule(bundle):
    """A replay is a decision somebody makes, not a thing that happens every night."""
    assert "schedule" not in bundle["resources"]["jobs"]["replay_month"]


def test_the_scheduled_job_is_paused_because_nothing_can_run_yet(bundle):
    """Unpausing a schedule against a workspace that does not exist is a daily failure
    notification and nothing else."""
    schedule = bundle["resources"]["jobs"]["build_gold"]["schedule"]
    assert schedule["pause_status"] == "PAUSED"
    assert schedule["timezone_id"] == "UTC"


def test_every_job_task_names_an_environment_the_job_declares(bundle):
    """A task naming an environment key the job does not define fails at run time.

    Serverless jobs carry their compute as an environments block and the link between
    the two is a string, which is the kind of reference nothing checks until a deploy.
    """
    for name, job in bundle["resources"]["jobs"].items():
        declared = {env["environment_key"] for env in job.get("environments", [])}
        for task in job["tasks"]:
            key = task.get("environment_key")
            if key is not None:
                assert key in declared, f"{name}.{task['task_key']} wants {key}"


def test_no_job_pins_a_cluster_node_type(bundle):
    """Every arm of this project has deferred the node type on purpose.

    A node type chosen before a load has been measured is a cost decision made on
    nothing, and the pipeline settings and the Terraform both say so.

    Walks the parsed document rather than grepping the text, for the reason in
    test_no_task_declares_a_wheel_this_repository_does_not_build. A cluster block can
    be nested several levels down inside a task, so the walk is recursive.
    """
    pinned = []

    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("node_type_id", "num_workers", "driver_node_type_id"):
                    pinned.append(f"{path}/{key}")
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f"{path}/{i}")

    walk(bundle, "")
    assert pinned == []

def test_every_task_python_file_is_committed(bundle):
    """The check that caught the wheel entry points.

    The jobs were first written as `python_wheel_task`, naming a package and three
    entry points. This repository builds no wheel and declares no entry points, so all
    three were strings pointing at nothing and a deploy would have failed at run time
    with a missing module. A file path can be checked from here and a package name
    cannot, which is why the tasks are `spark_python_task` now.
    """
    found = 0
    for name, job in bundle["resources"]["jobs"].items():
        for task in job["tasks"]:
            spec = task.get("spark_python_task")
            if spec is None:
                continue
            found += 1
            path = spec["python_file"]
            assert (ROOT / path).is_file(), f"{name}.{task['task_key']} runs {path}, which is not committed"
    assert found == 3


def test_no_task_declares_a_wheel_this_repository_does_not_build(bundle):
    """A wheel task is fine once there is a wheel. There is not one.

    Left as a check rather than a comment because the next person to add a task will
    copy the Databricks documentation, and the documentation uses a wheel.

    Reads the parsed tasks and not the file text. The first version grepped the text
    and failed on the comment in databricks.yml that explains why there is no wheel
    task, which is a check reporting its own documentation as the defect.
    """
    for name, job in bundle["resources"]["jobs"].items():
        for task in job["tasks"]:
            assert "python_wheel_task" not in task, f"{name}.{task['task_key']}"
    assert not list(ROOT.glob("*.whl"))


def test_the_replay_job_passes_the_label_the_script_requires(bundle):
    """scripts/replay_month.py refuses to run without a label.

    The job declares the parameter and the task has to actually pass it through, and
    those are two separate places that can disagree.
    """
    job = bundle["resources"]["jobs"]["replay_month"]
    declared = {p["name"] for p in job["parameters"]}
    assert declared == {"months", "replay_label"}
    task = job["tasks"][0]
    passed = task["spark_python_task"]["parameters"]
    assert "--label" in passed
    assert "{{job.parameters.replay_label}}" in passed
    assert "{{job.parameters.months}}" in passed


def test_the_readme_admits_the_job_scripts_are_not_ready_for_a_workspace(bundle):
    """The gap a reviewer would find first in this bundle.

    Both python tasks run scripts that resolve their landing root from their own file
    location, and build_gold.py has no flag to override it. On a workspace they would
    read and write the job checkout instead of the external location, so the bundle is
    correct and the thing it launches is not. Asserted here rather than left as a note,
    because a bundle that looks deployable and is not is worse than one that says so.
    """
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "would not write to storage if they ran" in text
    source = (ROOT / "scripts" / "build_gold.py").read_text(encoding="utf-8")
    assert "--root" not in source, (
        "build_gold.py now takes a root, so the README limitation and this check are "
        "both stale and should go"
    )
