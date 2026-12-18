"""Unity Catalog grants, declared as data, and a probe that resolves them.

Grants are written here rather than as a list of GRANT statements because a GRANT
statement says what was asked for and not what a principal ends up able to read. Those
are different, and the difference is where the mistakes live.

Three things make them differ in Unity Catalog.

Privileges inherit downward. SELECT on a schema reaches every table in that schema,
including a table added next week that nobody thought about when the grant was written.

Reading a table needs a chain and not a privilege. USE CATALOG on the catalog, then USE
SCHEMA on the schema, then SELECT on the table or on something above it. A principal
holding SELECT and nothing else reads nothing, and a principal holding the whole chain
through a schema level SELECT reads everything.

A row filter is per table. A principal scoped to one carrier is only scoped on tables
that carry the filter. On every other table in reach it reads the whole thing. This is
the same shape as the finding recorded in gross-margin-bigquery on 2026-11-01, where
nine of thirteen marts were readable whole by every regional role because absence of a
policy filters nothing.

So `reach` walks the chain for every principal and every table and answers one of
whole, filtered or refused. Nothing here has been applied to a workspace. There is no
subscription. What is graded is the declaration against the star schema it claims to
cover, which catches a grant naming a table that does not exist and a table no grant
reaches.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import star

CATALOG = "flightdelay"
GOLD = "gold"
SILVER = "silver"
QUARANTINE = "quarantine"

#: Schemas this project declares. Bronze is deliberately absent and that is a decision
#: rather than an omission. Nobody reads bronze except the pipeline's own identity.
SCHEMAS = (GOLD, SILVER, QUARANTINE)

USE_CATALOG = "USE CATALOG"
USE_SCHEMA = "USE SCHEMA"
SELECT = "SELECT"


@dataclass(frozen=True)
class Grant:
    """One privilege on one securable.

    `securable` is a dotted name. One part is the catalog, two is a schema and three is
    a table. The probe reads the shape rather than a type field, because a type field
    that disagrees with the name is a third thing to keep in step.
    """

    principal: str
    privilege: str
    securable: str
    why: str = ""

    @property
    def parts(self) -> tuple:
        return tuple(self.securable.split("."))


@dataclass(frozen=True)
class RowFilter:
    """A row filter bound to one table, and the column it reads.

    `applies_to` is the set of principals the filter narrows. A filter function in
    Unity Catalog is bound to the table and decides per caller, so a principal outside
    this set passes through it untouched.
    """

    table: str
    column: str
    function: str
    applies_to: tuple
    why: str


ANALYST = "flightdelay_analyst"
CARRIER_ANALYST = "flightdelay_carrier_analyst"
ENGINEER = "flightdelay_engineer"
DASHBOARD = "flightdelay_dashboard_sp"

PRINCIPALS = (ANALYST, CARRIER_ANALYST, ENGINEER, DASHBOARD)

GRANTS = (
    # The analyst reads the whole star. Granted at the schema so a table added later is
    # covered, which is the convenience that makes schema level grants popular and is
    # also the thing the probe exists to make visible.
    Grant(ANALYST, USE_CATALOG, CATALOG),
    Grant(ANALYST, USE_SCHEMA, f"{CATALOG}.{GOLD}"),
    Grant(ANALYST, SELECT, f"{CATALOG}.{GOLD}", why="Every gold table, now and later."),

    # The carrier analyst sees the same star narrowed to their own carrier's legs.
    Grant(CARRIER_ANALYST, USE_CATALOG, CATALOG),
    Grant(CARRIER_ANALYST, USE_SCHEMA, f"{CATALOG}.{GOLD}"),
    Grant(CARRIER_ANALYST, SELECT, f"{CATALOG}.{GOLD}.{star.FACT_FLIGHT_LEG.name}"),
    Grant(CARRIER_ANALYST, SELECT, f"{CATALOG}.{GOLD}.{star.DIM_DATE.name}"),
    Grant(CARRIER_ANALYST, SELECT, f"{CATALOG}.{GOLD}.{star.DIM_AIRPORT.name}"),
    Grant(CARRIER_ANALYST, SELECT, f"{CATALOG}.{GOLD}.{star.DIM_CARRIER.name}"),
    Grant(CARRIER_ANALYST, SELECT, f"{CATALOG}.{GOLD}.{star.DIM_AIRCRAFT.name}"),

    # The engineer reads the layers underneath so a quarantined row can be chased back
    # to the bronze file it came from.
    Grant(ENGINEER, USE_CATALOG, CATALOG),
    Grant(ENGINEER, USE_SCHEMA, f"{CATALOG}.{GOLD}"),
    Grant(ENGINEER, USE_SCHEMA, f"{CATALOG}.{SILVER}"),
    Grant(ENGINEER, USE_SCHEMA, f"{CATALOG}.{QUARANTINE}"),
    Grant(ENGINEER, SELECT, f"{CATALOG}.{GOLD}"),
    Grant(ENGINEER, SELECT, f"{CATALOG}.{SILVER}"),
    Grant(ENGINEER, SELECT, f"{CATALOG}.{QUARANTINE}"),

    # The dashboard runs as a service principal and reads only what its queries name.
    Grant(DASHBOARD, USE_CATALOG, CATALOG),
    Grant(DASHBOARD, USE_SCHEMA, f"{CATALOG}.{GOLD}"),
    Grant(DASHBOARD, SELECT, f"{CATALOG}.{GOLD}"),
)

ROW_FILTERS = (
    RowFilter(
        table=f"{CATALOG}.{GOLD}.{star.FACT_FLIGHT_LEG.name}",
        column="carrier_key",
        function=f"{CATALOG}.{GOLD}.carrier_scope",
        applies_to=(CARRIER_ANALYST,),
        why="A carrier analyst reads their own legs and not a competitor's.",
    ),
)

FILTERED_TABLES = {rf.table: rf for rf in ROW_FILTERS}

WHOLE = "whole"
FILTERED = "filtered"
REFUSED = "refused"

#: Nothing of that name is declared. Separate from refused on purpose. Refused means
#: the grants say no and absent means there is nothing there to say no about, and a
#: probe that reports the first for the second is the defect described below.
ABSENT = "absent"


def _held(principal: str, privilege: str, securable: str) -> bool:
    return any(
        g.principal == principal and g.privilege == privilege and g.securable == securable
        for g in GRANTS
    )


#: Every table this project puts in the catalog, not only the star.
#:
#: The first version of this module built the survey from star.TABLES, which meant the
#: probe could not see the quarantine table added on the same day. A table absent from
#: the survey is reported by nothing and filtered by nothing, which is the 2026-11-01
#: gross-margin finding in a second costume. The inventory is declared here instead and
#: tests/test_unity_catalog.py asserts the star half of it still matches star.TABLES.
TABLES_IN_INVENTORY = (
    tuple(f"{CATALOG}.{GOLD}.{t.name}" for t in star.TABLES)
    + (f"{CATALOG}.{SILVER}.flight_leg", f"{CATALOG}.{QUARANTINE}.flight_leg")
)

#: Views this project creates. The dashboard reads the quarantine table through this
#: one, so the dashboard's service principal needs no grant on the quarantine schema.
VIEWS = (f"{CATALOG}.{GOLD}.quarantine_flight_leg",)

INVENTORY = TABLES_IN_INVENTORY + VIEWS


def table_names(schema: str | None = None) -> tuple:
    """Fully qualified table names, all of them or one schema's.

    No default of gold. A caller that wants gold says gold, because a survey silently
    scoped to one schema is how the quarantine table went unseen.
    """
    if schema is None:
        return INVENTORY
    return tuple(t for t in INVENTORY if t.split(".")[1] == schema)


def reach(principal: str, table: str) -> str:
    """What this principal gets from this table. One of whole, filtered or refused.

    The chain is checked in the order Unity Catalog checks it, so a principal missing
    USE CATALOG is refused whatever SELECT it holds. Then SELECT is looked for on the
    table and on each ancestor, because the privilege inherits downward.

    Existence is checked first and that is here because of a defect found on
    2026-12-18. The first version walked the grants only, so a schema level SELECT made
    every name under that schema answer whole, including names nothing creates. Asked
    about flightdelay.gold.table_i_invented it answered whole. The dashboard's own gate
    then passed for a view no DDL declared, which is a green check on an absent object.

    This is the 2026-12-17 shape in a second place. There it was a control that recovered
    a value by inverting the transform that produced it and so could not fail. Here it is
    a reachability check that could not report the one thing it was written to catch.
    """
    if table not in INVENTORY:
        return ABSENT
    catalog, schema, _ = table.split(".")
    if not _held(principal, USE_CATALOG, catalog):
        return REFUSED
    if not _held(principal, USE_SCHEMA, f"{catalog}.{schema}"):
        return REFUSED
    selectable = (
        _held(principal, SELECT, table)
        or _held(principal, SELECT, f"{catalog}.{schema}")
        or _held(principal, SELECT, catalog)
    )
    if not selectable:
        return REFUSED
    row_filter = FILTERED_TABLES.get(table)
    if row_filter is not None and principal in row_filter.applies_to:
        return FILTERED
    return WHOLE


def reach_matrix(schema: str | None = None) -> dict:
    """Every principal against every table in the inventory, or in one schema."""
    return {
        principal: {table: reach(principal, table) for table in table_names(schema)}
        for principal in PRINCIPALS
    }


def carrier_identifying_tables() -> tuple:
    """Tables carrying something that names a carrier.

    The row filter narrows one table. This is the list a reader needs beside it, so
    that the tables a carrier scoped principal could read whole are visible rather than
    implied by the filter's absence.
    """
    return (
        f"{CATALOG}.{GOLD}.{star.FACT_FLIGHT_LEG.name}",
        f"{CATALOG}.{SILVER}.flight_leg",
        f"{CATALOG}.{QUARANTINE}.flight_leg",
    )


def unfiltered_exposure() -> dict:
    """For each principal the row filter claims to narrow, what it still reads whole.

    A row filter is per table and this is the question it cannot answer by itself. The
    answer being empty is the thing worth asserting in a test, because a new table in
    one of these schemas changes it without anybody editing this module.
    """
    scoped = sorted({p for rf in ROW_FILTERS for p in rf.applies_to})
    out = {}
    for principal in scoped:
        out[principal] = [
            table
            for table in carrier_identifying_tables()
            if reach(principal, table) == WHOLE
        ]
    return out


def grant_sql() -> str:
    """The grants as SQL, in the order Unity Catalog needs them.

    Rendered from the same tuples the probe reads, so a statement cannot describe a
    grant the probe does not know about.
    """
    lines = []
    for privilege in (USE_CATALOG, USE_SCHEMA, SELECT):
        for grant in GRANTS:
            if grant.privilege != privilege:
                continue
            kind = {1: "CATALOG", 2: "SCHEMA", 3: "TABLE"}[len(grant.parts)]
            statement = (
                f"GRANT `{grant.privilege}` ON {kind} {grant.securable} "
                f"TO `{grant.principal}`;"
            )
            lines.append(f"-- {grant.why}" if grant.why else None)
            lines.append(statement)
    return "\n".join(line for line in lines if line) + "\n"
