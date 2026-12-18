"""The silver layer's expectations, declared once and read by three things.

The Lakeflow pipeline source is rendered from this. The local transform in
flightdelay.silver raises the matching code. And tests/test_expectations.py grades one
against the other, because a declaration that drifts from the pipeline it describes is
worse than no declaration at all.

Lakeflow has no quarantine action. It has three, and the names here are the names the
decorators use. `expect` records the violation and keeps the row. `expect_or_drop`
drops it. `expect_or_fail` stops the pipeline. Quarantine is a pattern built on top of
the first one: keep every row, carry a boolean saying whether it passed, then split the
stream into a valid table and a quarantine table on that boolean. So a quarantining
expectation in this module renders as `expect` plus a place for the row to land, and
QUARANTINE below is this project's word rather than Databricks vocabulary.

That matters because the blueprint line for today asked for expectations that
quarantine, and reading it as a flag to set would have produced a pipeline that drops.

One of the eight guards is not expressible as an expectation and that is recorded here
rather than worked around. See ARRIVAL_DAY below.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Keep the row, flag it, and let a downstream split route it to the quarantine table.
QUARANTINE = "quarantine"

#: The row never reaches silver. Nothing in this project uses it yet and it is here
#: because a reader comparing this module against the Databricks documentation will
#: look for it.
DROP = "drop"

ACTIONS = (QUARANTINE, DROP)

#: The boolean column the quarantine split reads. Named so it cannot collide with a
#: BTS column, all of which are upper camel.
VERDICT_COLUMN = "_passed_expectations"


@dataclass(frozen=True)
class Expectation:
    """One rule, in both vocabularies.

    `code` is what flightdelay.silver reports when the rule refuses a row, and it is
    the key the measurement record counts by. `predicate` is true when the row is good,
    which is the direction Lakeflow wants and the opposite of how the local transform
    reads.
    """

    code: str
    predicate: str | None
    action: str
    why: str

    @property
    def expressible(self) -> bool:
        """Whether this rule can be written as a predicate over one bronze row."""
        return self.predicate is not None


# Cancelled and diverted are not bad rows. They are real scheduled rotations with no
# actual times, and the rotation chain pass needs them, so they are held rather than
# dropped. This is the reason the project wanted quarantine rather than drop in the
# first place.
NOT_CANCELLED = Expectation(
    code="cancelled",
    predicate="Cancelled NOT LIKE '1%'",
    action=QUARANTINE,
    why="A cancelled leg has no actual times and is still part of an aircraft's day.",
)

NOT_DIVERTED = Expectation(
    code="diverted",
    predicate="Diverted NOT LIKE '1%'",
    action=QUARANTINE,
    why="A diverted leg did not arrive where the schedule says and its block time lies.",
)

# These two read dim_airport rather than a timezone table on purpose. The offsets in
# that dimension were solved from the publisher's own schedule, so the set of airports
# this pipeline can place in UTC is exactly the set that dimension holds.
ORIGIN_OFFSET_KNOWN = Expectation(
    code="no_offset_for_origin",
    predicate="Origin IN (SELECT iata_code FROM dim_airport)",
    action=QUARANTINE,
    why="Without an origin offset the departure cannot be placed on the UTC timeline.",
)

DEST_OFFSET_KNOWN = Expectation(
    code="no_offset_for_dest",
    predicate="Dest IN (SELECT iata_code FROM dim_airport)",
    action=QUARANTINE,
    why="Without a destination offset the arrival cannot be placed on the UTC timeline.",
)

# Empty is the only value parse_hhmm answers None for. Anything else that is not four
# digits raises, which is deliberate and is not a quarantine case. So the predicate is
# emptiness and not parseability, and a format change still stops the run.
SCHEDULED_DEPARTURE_PRESENT = Expectation(
    code="no_scheduled_departure_time",
    predicate="trim(CRSDepTime) <> ''",
    action=QUARANTINE,
    why="The scheduled departure is the anchor every other instant on the leg hangs off.",
)

ACTUAL_ARRIVAL_PRESENT = Expectation(
    code="no_actual_arrival_time",
    predicate="trim(ArrTime) <> ''",
    action=QUARANTINE,
    why="No arrival wall clock means no arrival instant and no block time.",
)

DEPARTURE_DELAY_PRESENT = Expectation(
    code="no_departure_delay",
    predicate="trim(DepDelay) <> ''",
    action=QUARANTINE,
    why="The actual departure is the scheduled one plus this, so it is not optional.",
)

# The one that is not an expectation. Whether an arrival day exists is the answer to a
# search over candidate days, not a property of any column in the row, so there is no
# predicate a Lakeflow expectation could evaluate. It has to stay in the transform.
#
# Worth being exact about what this costs. An expectation is evaluated per row against
# that row, and this guard needs the output of the derivation it is guarding. Writing
# it as a predicate would mean recomputing the search inside the predicate, which is
# the derivation again rather than a check on it.
ARRIVAL_DAY = Expectation(
    code="no_arrival_day_after_departure",
    predicate=None,
    action=QUARANTINE,
    why="No candidate arrival day puts the arrival after the departure. Derived, not read.",
)

EXPECTATIONS = (
    NOT_CANCELLED,
    NOT_DIVERTED,
    ORIGIN_OFFSET_KNOWN,
    DEST_OFFSET_KNOWN,
    SCHEDULED_DEPARTURE_PRESENT,
    ACTUAL_ARRIVAL_PRESENT,
    DEPARTURE_DELAY_PRESENT,
    ARRIVAL_DAY,
)

BY_CODE = {rule.code: rule for rule in EXPECTATIONS}

CODES = tuple(rule.code for rule in EXPECTATIONS)


def expressible() -> tuple:
    """The rules a Lakeflow expectation can evaluate."""
    return tuple(rule for rule in EXPECTATIONS if rule.expressible)


def combined_predicate() -> str:
    """One SQL expression that is true when every expressible rule passes.

    This is what the quarantine split reads and it is also what the local equivalence
    probe evaluates, so the two sides are comparing the same text.
    """
    return " AND ".join(f"({rule.predicate})" for rule in expressible())


def first_failure_expression() -> str:
    """SQL answering which rule refuses a row first, or the empty string for a good row.

    combined_predicate is a conjunction and that turned out to be too weak to grade the
    rules one at a time. On 2026-12-18 a deliberately loosened cancelled predicate
    produced no disagreement at all, because a cancelled leg has no arrival time either
    and the arrival clause held the same rows back. One broken clause inside an AND is
    invisible whenever another clause covers its rows.

    So the comparison reads this instead. The order matches the order the transform
    checks in, which is what makes the two answers comparable row by row rather than
    only as two totals.
    """
    branches = "\n".join(
        f"  WHEN NOT ({rule.predicate}) THEN '{rule.code}'" for rule in expressible()
    )
    return f"CASE\n{branches}\n  ELSE ''\nEND"


def expect_all_arguments() -> dict:
    """The dict Lakeflow's expect_all decorator takes, name to predicate."""
    return {rule.code: rule.predicate for rule in expressible()}


def pipeline_source(catalog: str, schema: str) -> str:
    """The Lakeflow pipeline module, rendered.

    Rendered rather than hand written for the reason recorded on 2026-11-16 and applied
    to the DDL on 2026-12-16. A column list or a rule list copied into a second file is
    joined by nobody. This file has never run, because there is no workspace, and the
    README says so.
    """
    rules = expect_all_arguments()
    width = max(len(name) for name in rules)
    rendered = ",\n".join(
        f'        {name!r:<{width + 2}}: {predicate!r}' for name, predicate in rules.items()
    )
    unexpressed = "\n".join(
        f"#   {rule.code}: {rule.why}" for rule in EXPECTATIONS if not rule.expressible
    )
    return f'''"""Bronze to silver for the BTS on time feed, with the quarantine split.

Generated by flightdelay.expectations.pipeline_source. Edit that module, not this file.

Every row that Auto Loader reads reaches one of two tables. The expectations below do
not drop anything, because a cancelled or diverted leg is still part of an aircraft's
day and the rotation chain pass needs it. They record a verdict and the split routes on
it.

These rules could not be written as a predicate and stay in the transform:
{unexpressed}
"""

import dlt
from pyspark.sql import functions as F

CATALOG = {catalog!r}
SCHEMA = {schema!r}
VERDICT = {VERDICT_COLUMN!r}

EXPECTATIONS = {{
{rendered},
}}


@dlt.view(name="bronze_ontime_graded")
@dlt.expect_all(EXPECTATIONS)
def bronze_ontime_graded():
    """Every bronze row, carrying whether it passed.

    expect_all and not expect_all_or_drop. The verdict column is computed from the same
    predicate text the expectations use, so the split cannot disagree with the metrics
    the pipeline reports.
    """
    graded = dlt.read_stream("bronze_ontime")
    return graded.withColumn(VERDICT, F.expr({combined_predicate()!r}))


@dlt.table(name="silver_flight_leg")
def silver_flight_leg():
    return dlt.read_stream("bronze_ontime_graded").filter(F.col(VERDICT))


@dlt.table(
    name="quarantine_flight_leg",
    comment="Rows no expectation passed. Kept so the count has rows behind it.",
)
def quarantine_flight_leg():
    return dlt.read_stream("bronze_ontime_graded").filter(~F.col(VERDICT))
'''
