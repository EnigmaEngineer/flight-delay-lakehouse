# Flight delay propagation lakehouse

Works out how much of a flight's delay was inherited from the aircraft's previous leg,
and grades that answer against the figure the carrier reported for the same flight. The
landing side runs anywhere with Python and no account.

```
python scripts/land_months.py --months 3 --through 2026-9
python scripts/expand_months.py
python scripts/normalise_month.py --year 2026 --month 9
```

## What is real and what is not

**The flight data is real.** US Bureau of Transportation Statistics on time performance,
one archive per month, downloaded from the publisher over HTTPS with no key. Three months
are landed and verified in the figures below.

**No cloud resource exists.** Everything under `infra/` is written and validated and has
never been applied, because there is no Azure subscription attached to this project yet.
No workspace, no storage account, no spend. The landing root is a local directory using
the same relative paths the storage account will use, so the only thing that changes when
a subscription appears is the scheme and the host.

**Nothing is synthetic.** There is no generator in this repository. Where a number could
not be measured, it is absent rather than estimated.

## Why the carrier reported column matters

BTS publishes delay minutes split by cause and one of those causes is a late inbound
aircraft. That column is the carrier's own attribution for the same flight this project
computes an attribution for. So the dataset carries part of its own answer key and the
propagation logic can be graded against a figure this code did not produce.

That grading is built. It lives in `flightdelay/attribution.py` and the section below
reports what it found. The column is also checked for presence on every landing, because
losing it would quietly remove the only independent check this project has.

## Architecture

```
transtats.bts.gov
      |
      |  HEAD, then stream to a temporary name and rename
      v
raw/bts_ontime/year=YYYY/month=MM/YYYY_M.zip        the publisher's archive, untouched
      |
      |  three integrity routes, then a header probe
      |
      +--> landing manifest in measurements/        committed, the archives are not
      |
      |  expand the CSV member, stream it, leave the readme behind
      v
bronze/bts_ontime/year=YYYY/month=MM/YYYY_MM_ontime.csv
      |
      |  Auto Loader reads this container. Every column a string, rescue on.
      |  The options and the schema live in flightdelay/bronze.py and the read
      |  itself needs a Databricks workspace, so nothing here has run it.
      v
silver                                               UTC instants, block time, quarantine
      |
      |  offsets derived from the schedule, not a timezone table
      |  three checks, one of which cannot refuse anything
      v
gold                                                 rotation chains, not built yet
```

## Normalising to UTC

Every time column in the feed is four digits of local wall clock with no date and no
zone. A rotation chain is one aircraft's flights in the order they happened, so ordering
them needs instants. Get a zone wrong on one leg and the chain reorders, which raises
nothing and attributes a propagated delay to the wrong inbound flight.

The feed ships no timezone for any airport and the FAA registry refuses this host, so
the offsets are derived out of the publisher's own schedule instead of typed from a
table. For a scheduled flight the elapsed time is a real duration while the two wall
clocks are read off clocks that disagree, so every route states the difference between
its two airports. One known offset then propagates across the route graph.

```
routes 5786, airports 353, reached from one anchor 353
conflicting assignments 0, offsets that are not a whole hour 0
```

Phoenix came out at UTC minus seven and Honolulu at minus ten while their neighbours came
out an hour further forward. That is the daylight saving exception those two places are
famous for and nothing here was told about it.

### What each check can see

Three checks run over the normalised rows. Two of them are weaker than they look, and the
table below is why. Each column is the number of rows refused with one airport's offset
deliberately moved.

```
offsets used                  block > 0   taxi identity   chain monotonic
correct offsets                       0               5                 5
DEN out one hour                      0           53666               583
DEN out one day high                  0               5             19023
DEN out one day low                   0               5             18643
Guam and Saipan left wrapped          0               5                10

rows checked 563591, rotation links 557889
```

Read it as follows.

`block > 0` reports nothing, ever. The arrival day search only returns a day whose
instant falls after the departure, so a non positive block time is unreachable. The
project spec asked for this assertion and in this construction it is the search's own
postcondition rather than a check on the data.

The taxi identity compares the block time against TaxiOut plus AirTime plus TaxiIn, which
are three measured durations that no clock reading touches. An offset out by an hour
shows up on 53,666 rows. An offset out by a whole day shows up on none of them, because
the day search moves the arrival by the same day it moved the departure and the
difference survives untouched.

The rotation chain is the only check that sees a whole day, and a whole day is exactly
what a date line error costs. Guam and Saipan resolve to minus fourteen hours rather than
plus ten, because the route graph determines an offset only modulo a day. Lifting them
takes the broken links from 10 to 5.

The five that remain under correct offsets are the publisher's own. Four rows carry an
ActualElapsedTime that disagrees with their own arrival time by two to sixty minutes, and
the fifth is a 433 minute Dallas to Baltimore leg overlapping the one before it by 150
minutes.

### Midnight and 2400

```
arrival on the day before FlightDate   30
arrival on FlightDate                  540001
arrival on the next day                23544
arrival two days later                 16
```

An actual time can read 2400, which means the end of the day and not the start of it.
Reading it as zero moves the instant back twenty four hours. It appears on 251 arrival
times and 50 departure times in 2026-09 and on no scheduled time at all.

The departure side never guesses at a date. DepDelay is the publisher's signed minute
difference between the actual and scheduled departure, so adding it to the scheduled
local time carries the day with it.

## How a landing is verified

The obvious version of this step hashes the file on disk and writes the hash down as the
truth. That records a cut off download as correct, and every later check against that
record agrees with it. So each route here compares the bytes on disk against a number
that came from somewhere else.

| Route | Compares against | Cannot catch |
|---|---|---|
| size | the length the publisher advertised in its own response header | a flipped byte, because the length does not move |
| member checksum | the CRC32 the publisher's zipper wrote into the archive directory | an archive rebuilt from other content, because both numbers move together |
| shape | whether the response is a zip at all | nothing about the contents |
| header | the column names the later layers depend on | a column that is present and wrong |

None of them catch a corrected republication carrying a fresh checksum. So the
publisher's etag and last modified value are recorded next to each month, and a later run
can be handed an earlier manifest.

```
python scripts/land_months.py --months 3 --through 2026-9 \
    --compare-against measurements/landing-2026-12-11.json
```

A month whose validators moved is reported and still lands. That is deliberate. A changed
etag means the publisher rebuilt the file and says nothing about whether the new one is
worse, so refusing would turn a correction into an outage. The manifest records which
months moved and which fields moved on them, for a person to read. It is a tell rather
than a check and the difference is the point.

A note on the checksum route, because it is the one with a trap in it. Python's
`zipfile.open` verifies the stored CRC itself and raises when it disagrees, so a
comparison written on top of it never sees two different numbers. It reports the stored
value back as though it had been recomputed. The member is decompressed directly here for
that reason, and the two numbers in the manifest are genuinely independent.

A missing month is the case worth knowing about. The publisher answers a month it has not
released with a web page of roughly 100 KB, which is a believable file size, so a landing
step that treats the status as advisory writes an error page under a month prefix and
nothing downstream notices until a parse fails three layers later.

## The gold star schema

One row per scheduled flight leg, four dimensions around it, and the rotation chain the
propagated delay attribution is built on. `scripts/build_gold.py --year 2026 --month 9` writes the
five tables under `landing/gold` and the Databricks DDL under `warehouse/`. The column
lists live in `flightdelay/star.py` and both outputs render from them, because a column
list written once in SQL and once in a writer is a namespace joined by nobody.

```
                         dim_date
                            |
     dim_airport ---- fact_flight_leg ---- dim_carrier
   origin and dest           |
     in two roles       dim_aircraft
```

**The grain is the leg and not the flight number.** The tuple a reader reaches for is
carrier and flight number and date, and in September it is not unique. 89,458 of those
tuples carry more than one leg and 183,341 legs sit under them, with one tuple carrying
seven. That is a through flight reported as its separate legs. Origin is in the business
key for that reason rather than because it reads better.

**The chain is one aircraft's legs in the order they happened.** Sorting them is this
module's own choice, so nothing here grades the order back. What is graded is the pair of
columns the sort never touches. The previous leg's destination against this leg's origin,
and the previous leg's arrival against this leg's departure.

**Why a leg has no usable inbound is the attribution's denominator.** Of 563,591 legs, 550,985
have a previous leg that lands where they depart before they depart. 5,702 are the first
leg that tail flew inside the month. 6,899 are discontinuous, which means the aircraft
landed somewhere other than where it next departed. Five overlap, which means the
publisher disagrees with itself about one of them.

A held leg accounts for 2,155 of those 6,899. A cancelled or diverted leg gets
quarantined in silver, and if one departs from the airport the chain is missing then the
gap is this pipeline's own doing. 4,744 are left over and they are a carrier this feed
does not cover, a ferry flight, or a defect. That number is not explained yet.

**The held leg has to have flown in the gap.** Asking only whether the tail ever departed
that airport in the month answers 2,637, and a gap in this data runs up to 27 days, so
over that span the question is barely a constraint. Requiring the held leg to fall
between the inbound arrival and this departure answers 1,947. The published 2,155 allows
a day either side, because `FlightDate` is a local calendar date and the two bounds are
UTC instants. All three are in the gold record.

**Ground time on the usable links** runs 35 minutes at the fifth percentile, 74 at the
median and 783 at the ninety fifth. The long tail is an aircraft sitting overnight.

## Propagated delay against the carrier's own number

The model is one line of arithmetic. An inbound lands, the aircraft needs some minimum
time on the ground, and whatever that pushes past the scheduled departure is forced.
That minimum turn time is the only free parameter and the feed does not carry it, so it
is swept from zero to sixty minutes rather than chosen. `flightdelay/attribution.py`
holds the arithmetic and every figure below names the turn time it came from.

**The denominator comes first.** 125,070 legs have both a usable inbound and a reported
cause split, which is the whole population the model can be graded on. 12,606 legs have
no usable inbound at all. 425,915 have one and carry no split, because BTS only asks for
a split once the arrival delay reaches fifteen minutes.

**Two turn times both look like the answer and they are nine minutes apart.** The
month's propagated minutes come out right at 32. Per leg agreement is best at 41, where
46,309 legs land within fifteen minutes of the carrier's figure. At 41 the model totals
4,075,907 minutes against a reported 3,461,500, which is 1.177 times as much. So one
answer reproduces the month and matches 0.3703 of the legs. The other matches as many
legs as this model ever will and overstates the month by a sixth. No single turn time
does both, and the whole sweep is in the gold record rather than only the two arms named
here.

**The answer key is an allocation and not a measurement.** BTS asks carriers to divide an
arrival delay into five causes and late aircraft is one of the five, so the column is the
operator's own opinion about the same flight. It does reconcile with itself. 128,833 rows
carry all five causes and 128,821 of them sum to the arrival delay they claim to split.
12 do not and the worst is off by 284 minutes.

**What the chain cannot reach is worse than average and the README said so before this
was built.** Of 67,911 legs blamed on a late aircraft, 66,104 have a usable inbound and
1,807 do not. The ones it cannot reach average 134.4 minutes against 52.4 for the rest,
so dropping them flatters the attribution rather than costing it nothing.

### The control that could not fail

The scheduled arrival instant is the one derived quantity the model rests on, and the
first control written for it scored 563,591 of 563,591. That score was the tell. It took
the arrival instant back to the destination's wall clock and compared it against
`CRSArrTime`, and the offset it added back is the same one that was taken off, so the
offset cancels. A minute of day is taken modulo 1440, so the arrival day cancels too.
Walked through four offsets and three day offsets the answer does not move once. It
grades three of the publisher's columns against each other and nothing in this
repository.

`ScheduledBlockControl` is the replacement and it can fail. The scheduled block time
falls out of two instants this project computed at two different airports, and the
publisher states the same duration in `CRSElapsedTime`, which the day search is kept away
from on purpose. Both offsets enter and they do not cancel. An hour of error reads 60 and
a day reads 1440.

Over the real month it refuses 9 of 563,591 rows. All 9 look like the publisher
disagreeing with itself rather than a solver error, and the count is what says so. One
airport's offset being wrong by an hour would flag every row touching that airport, which
runs to tens of thousands. Nine does not.

This is the first thing in the repository that can grade an airport's offset at all.
Until it was written nothing could. **It still cannot grade the anchor.** A uniform shift
moves every airport together and a block time is a difference, so the anchor survives
this control exactly as it survived the other two. That limitation is unchanged.

## Expectations, grants and the dashboard

Declared, validated, never deployed. There is no workspace. The Lakeflow pipeline in
`pipelines/` is rendered from `flightdelay/expectations.py` and has never run, the grants
in `pipelines/grants.sql` have never been applied, and the dashboard tiles are executed
against the gold CSVs in SQLite rather than against a SQL warehouse.

**Lakeflow has no quarantine action.** It has three. One keeps the row and records the
violation. One drops the row. One stops the pipeline. Quarantine is a pattern built on
the first of those: grade every row, carry the verdict in a column, then split the stream
into a valid table and a quarantine table on that column. Reading the blueprint line as a
flag to set would have produced a pipeline that drops, and a dropped cancelled leg takes
an inbound away from the next leg of the same aircraft.

Eight rules guard the bronze to silver step. Seven are a property of one row and render
as expectations. The eighth asks whether any candidate day puts the arrival after the
departure, which is the output of a search rather than a column, so it stays in the
transform and the pipeline configuration names it as a rule the pipeline does not
enforce.

**The predicates are compared against the transform row by row.** Both sides answer which
rule refused each row, and the comparison matches the two answers rather than two totals.
Over 2026-09 that is 570266 rows and no disagreement.

That number alone would be misleading and the record says why. Only two of the seven
expressible rules refuse anything on this month, so the comparison grades two of them and
attests nothing about the other five. The other two arms are controls.

```
2026-09   570266 rows    0 disagreements    cancelled and diverted exercised
2026-08   608389 rows    1 disagreement     the rule with no predicate, as expected
cancelled predicate loosened on 2026-09     4,864 rows held under the wrong rule
```

The middle row is a leg reported over three days late, which is the only row in three
landed months to reach the arrival day rule. The bottom row is the control that matters.
Both sides still held exactly 6,675 rows and still agreed on the total, and 4,864 of them
were being held for a reason neither side agreed on. A comparison of two totals reports
nothing there, which is what the first version of this comparison did.

**The held rows are now written.** A quarantine container has been declared since the
first commit and nothing wrote to it for a week. The counts were published and the rows
were dropped, so the container was empty and a reader could not ask why a leg was held.
The count is also keyed by rule now rather than by the first word of a sentence, which
had put five of the eight rules under one bucket named `no`.

**Reach rather than grants.** `flightdelay/unity_catalog.py` resolves what each principal
actually gets from each object, because a GRANT statement says what was asked for.
Privileges inherit downward, so SELECT on a schema reaches tables nobody has created yet.
Reading a table needs USE CATALOG and USE SCHEMA before SELECT does anything. And a row
filter is bound to one table, so a principal scoped to one carrier reads every other
table in reach whole.

The probe answered every table in the gold schema before it could see the quarantine
table added the same day, and it answered `whole` for `flightdelay.gold.table_i_invented`,
because a schema level grant covers every name under the schema whether or not anything
of that name is there. Both are fixed and both are graded. Absence is now its own answer
and is not the same as a refusal.

**Every tile runs, and that turned out to mean very little.** All six executed and
returned plausible rows on the first attempt. Every figure in one of them was wrong. The
gold tables are CSV on this host and the loader declared every column as text, so a
comparison against a numeric literal stayed lexicographic while SUM and AVG kept
coercing. The aggregating tiles were right and the one tile that bands a value by
comparing it was wrong in every row.

```
band                          before      after
60 to 179                          0    220,097
30 to 59                     245,817    174,884
180 or more                  216,176    146,167
under 30                      88,992      9,837
negative, the legs overlap     6,904          5
```

As text `100` sorts below `30` and `60` sorts above `180`. Two legs an hour apart landed
in two different wrong bands, the largest real band disappeared entirely, and the tile
reported 6,904 aircraft that departed before they arrived.

Nearly all of those were not negative at all. The tile filtered on an inbound leg id
being present, which is not the same as having a ground time, and the 6,899 discontinuous
legs carry the first and not the second. A missing ground time is an empty string in a
text column, and an empty string sorts below every bound in the expression, so each one
was reported as an overlap.

Fixing the column type and the filter is one fix rather than two. A filter on null does
nothing while the loader is spelling an absent value as an empty string.

The tile is graded against an answer key computed in Python now, over a fixture carrying
both cases, and a third check reproduces the text column defect so the reason for the
typed loader stays visible. The before column above is measured on every run rather than
remembered, in `text_column_control`.

## Measured

`scripts/measure.py` produces the block and a test rebuilds each line from
`measurements/latest.json`, so the document and the record cannot drift apart. Every
figure in it is a count or a byte total, which is deliberate. A millisecond does not
re-derive on another machine and so it is not committed here. The timings are below in
prose instead.

```
months landed                  3
archive bytes on disk          93216746
expanded csv bytes            820387379
members checked               6
members agreeing              6
  2026-07  archive 33075361  csv 286311394  ratio 8.66
  2026-08  archive 32030583  csv 275779587  ratio 8.61
  2026-09  archive 28110802  csv 258296398  ratio 9.19
header probe 2026-09        110 columns from 258296398 bytes, 5 reads
crc recheck 2026-09         2 members over 258308550 bytes, all agree True
missing month 2026-11      status 404, 108449 bytes of text/html
  walked from 2026-10, 1 released month(s) passed
```

### What the two reads cost, on this machine

Measured on one Windows host through a Linux VM, so treat it as an order of magnitude and
not a benchmark. Reading the header out of an archive took a best of five reads between
3.9 and 4.3 ms across six calls, and the slowest single read inside a call ranged from
5.1 to 9.4 ms. Recomputing every CRC32 in one month took 0.52 to 0.53 s over 258,308,550
expanded bytes, which is 491 to 495 MB per second.

The spread is the point. The header figure cannot resolve a change smaller than about ten
percent, and the per read figure not even a factor of two. These numbers were in the
gated block above until 2026-12-20, where the figure read 5.3 ms. Six calls that day put the same
measurement between 3.9 and 4.3, so it had moved outside its own published value and the
gate was right to fire. What the gate could not do is say whether the code changed or the
afternoon did.

The comparison still holds. Reading a header answers whether this is the right dataset and
costs milliseconds. Recomputing every checksum answers whether the bytes survived and
costs about half a second a month. They are different questions and only one of them is
cheap.

The missing month line is the one that moved. It read `2026-10  status 404` for nine days
and 2026-10 is now published, at 31,951,907 bytes of zip. The month is found rather than
named now. The probe walks forward from 2026-10 and stops at the first month the
publisher refuses, so the figure describes the feed as it is on the day it was measured.
A named month goes stale the week it ships, and this one did.

## Infrastructure

Validated with `terraform validate` against the provider versions in
`infra/.terraform.lock.hcl`. Never applied.

- Resource group, ADLS Gen2 storage account with the hierarchical namespace on, one
  container per layer.
- Databricks premium workspace and an assignment to an existing Unity Catalog metastore.
  The metastore is assigned rather than created, because there is one per region per
  account and creating one here would fight whatever already has it.
- An access connector with a system assigned identity, holding the storage role. Unity
  Catalog reaches storage through that, so no key material exists. Shared keys are turned
  off on the account.
- A deploy service principal with a federated credential rather than a client secret, so
  GitHub Actions authenticates with a short lived token.
- A monthly budget with alerts at half the amount and at a forecast of the full amount.
  Azure has no spending cap, so this is a tripwire and the teardown is what stops spend.

The container names are in `config/containers.json` and both tools read that file. The
landing client imports it and the configuration decodes it with `jsondecode`. That is
checked from both ends. `terraform validate` evaluates the `file` call and fails outright
when the JSON is absent, and a test compares the decoded list against what the landing
client imported. A container added in one place and forgotten in the other was the
failure worth removing, because it lands data at a path no external location covers and
a cluster reports that as a permission error.

## Replay, and which targets survive one

A replay re-reads months Auto Loader has already seen. It happens because a transform
was wrong or a month landed twice, and the source half is easy. Auto Loader keeps the
files it has seen in a checkpoint, so a replay under a fresh checkpoint reads them all
again. `flightdelay/replay.py` refuses to hand back the live checkpoint, for two
reasons that are each enough on their own. A replay reading it processes nothing and
reports success over zero rows. A replay writing to it moves the production stream's
position.

The target half is the part that is wrong by default. There is no single write mode for
the pipeline. There is one per target, and it comes from whether that target has a key
to merge on.

```
dim_date, dim_airport, dim_carrier, dim_aircraft, fact_flight_leg   merge   idempotent
quarantine_flight_leg                                               append  not
```

The star tables declare a primary key, so a merge on it settles however many times the
replay runs. The quarantine table has no primary key by construction. A held row never
reached silver and has no surrogate keys, and two legs of a through flight genuinely
share carrier and flight number and date. So there is nothing to match on and a replay
adds its rows again. `scripts/replay_month.py` prints that as a warning before anybody
runs one.

Running the local build twice does not show any of this. `warehouse.write_table` opens
its CSV with mode `w`, so a second run truncates and rewrites, and both targets come
back with the counts they started with. That is a check which cannot fail in the
direction it was written to catch. What is graded instead is the declared mode applied
to a target that accumulates, which is what `replay.apply_replay` models, and the module
says it is a model.

## Liquid clustering against partitioning, measured

The answer on this data is that liquid clustering does nothing, and the reason is size
rather than anything about clustering.

```
LAYOUT                    FILES   SMALLEST   ONE DAY OF SEPTEMBER
                                             files opened   rows read per row wanted
partitioned by date          30      16309              1                       1.0
partitioned by origin       353          1            350                      31.5
clustered on date, carrier    1     563591              1                      31.6
unpartitioned                 1     563591              1                      31.6
```

The gold fact is 563591 rows and 88661346 bytes, which is 84.6 MiB. A Delta file for a
table this size is around 128 MiB, so the whole month is one file. A single file is read whole or skipped whole, so
every clustered arm reports exactly what an unpartitioned table reports, on all seven
predicates and not only this one. The columns in the clustering key make no difference
because there is nothing to put in a second file.

Partitioning is the only layout here that can skip, and that is not a point in its
favour. It skips only on its own column. Partitioned by date reads 1.0 rows for every
row a one day predicate wants and 11501.9 for a single origin airport. Partitioned by
origin inverts both. And 353 files for 563591 rows is the small file problem as a
number, with the smallest holding 1 row.

So the sweep holds the rows fixed and shrinks the target file, which stands in for the
table growing.

```
TARGET    PARTITIONED BY DATE        CLUSTERED ON DATE, CARRIER
          files  rows per row        files  rows per row
128 MiB      30           1.0            1          31.6
 32 MiB      30           1.0            3          11.9
  8 MiB      30           1.0           11           6.0
  2 MiB      60           1.0           43           1.5
```

Clustering needs the table to reach about 43 files before it matches partitioning on the
one predicate both can act on, and at that point it is 1.5 against 1.0. The honest
reading is that this table is too small for the question to matter, and that a year of
months rather than one would be the first point at which it does.

Two ways the model flatters clustering, both worth knowing before quoting a figure from
it. Clustering is modelled as a sort on the key tuple, and liquid clustering does not
sort. It uses a space filling curve, which gives up locality on the first key to get it
on the second, so a real table sits below the first key figure here. And the model
assumes every file carries usable statistics, which Delta collects for the first 32
columns and this table has 17.

No wall time is reported anywhere above, because none was measured. There is no
Databricks here.

## What a load costs, and what the number is missing

The blueprint line for this was "Databricks units per load and backfill". Writing it
honestly turned out to be mostly about what cannot be said.

Every compute surface the bundle declares is serverless. There is no node type and no
worker count anywhere in `databricks.yml`, by a decision recorded in the file: a node
type chosen before anything has measured a load is a cost decision made on nothing.
Serverless bills on DBUs consumed, and DBUs consumed is a rate times a duration. Nothing
here has run on Databricks, so the duration does not exist and no arithmetic in this
repository will produce it.

So `flightdelay/cost.py` does three things and refuses a fourth. It reads the billable
surfaces out of the bundle, so a task added later shows up without anybody remembering.
It measures the work one load carries from the files on this disk. It multiplies a load
into a backfill, which is exact. And it raises rather than defaulting when asked for
units without a rate or a duration, because a default becomes a figure in a document and
a figure in a document reads as a measurement.

```
work per load, measured on this machine
  bronze, newest month                570266 rows    258296398 bytes
  gold fact                           563591 rows     88661346 bytes
  quarantine                            6675 rows       358603 bytes
  gold dimensions, 4 tables              396 rows         8647 bytes

billable surfaces, read out of databricks.yml
  flight_delay_silver          serverless pipeline DBU  x1 per load
  build_gold.land_month        serverless job DBU       x1 per load
  build_gold.gold              serverless job DBU       x1 per load
  replay_month.replay          serverless job DBU       x0 per load
                               total runs per load      x3

backfill                         3 months, 3 loads

units per load                   not available, no rate and no duration
units for the backfill           not available, same two inputs
```

The two blanks are the honest part. To fill them, take the DBU rate from the Databricks pricing
page for the workspace's region and compute tier. Then run one load and read the
duration off the job run. Then `cost.quote(rate, hours)` gives
units per load and the backfill, and the `Quote` it returns still carries
`measured=False`, because an estimate built from one observed run is not a measurement
either.

What the three runs per load means: the silver pipeline once, the landing task once and
the gold task once. The job's pipeline task is deliberately not counted, because the
pipeline it triggers is already in the list and counting both bills the same compute
twice. The replay job counts zero, because it has no schedule and costs nothing until
somebody runs one.

## Teardown

Declared, never executed, and it is not `terraform destroy`.

`terraform destroy` tears down what Terraform created. Two things it never created are
the catalog and the groups. The metastore is assigned rather than created, because there is
one per region per account. Everything under `flightdelay` was made by DDL and by the
pipeline instead. That covers the three schemas, the tables and the managed table data.
None of it is in the state file. The four groups the grants are written against are account level objects that the
configuration only references.

There is also an ordering trap. Unity Catalog deletes managed table data through the
access connector's identity. Destroy the connector or its role assignment first and the
catalog can no longer reach storage, so dropping it afterwards removes the metadata and
leaves the bytes behind. Deleting the storage account does remove them, so the money
stops either way. What survives is a metastore holding dead external locations and a
credential pointing at an identity that no longer exists, which the next project in that
region inherits.

The catalog goes first and the infrastructure second:

1. Drop the catalog and everything under it, in SQL against the workspace.
2. Drop the four groups, in SQL against the account.
3. `terraform destroy`. This is the step that stops spend.
4. Confirm in the portal that the resource group is gone and the budget alert with it.
   Azure has no spending cap, so a half destroyed estate with no alert on it is the
   worst state available.

`flightdelay/teardown.py` holds the steps and `tests/test_teardown.py` reads them against
`infra/*.tf` and `flightdelay/unity_catalog.py`. A resource added to the configuration
without a teardown step fails, and so does a step naming a resource that no longer
exists. That second direction matters as much as the first, because a step naming
something that is already gone reads as coverage and removes nothing.

## Known limitations

- **The bundle's job tasks would not write to storage if they ran.** `databricks.yml`
  points two tasks at `scripts/land_months.py` and `scripts/build_gold.py`. Those
  scripts resolve their landing root from the file's own location, and `build_gold.py`
  takes no flag to override it at all. On a workspace they would read and write the job
  checkout rather than the external location. The task wiring is right and the scripts
  are not ready for it, and `tests/test_bundle.py` pins that gap rather than letting it
  look finished. Fixing it is a root argument on `build_gold.py` and a `--root` on the
  landing task, and it is not done.

- **There is no cost figure.** Not an omission to fill in later by estimating. The
  bundle is serverless throughout, so units are a rate times a duration, and this project
  has run on Databricks exactly never. `flightdelay/cost.py` raises rather than
  defaulting either input and `tests/test_cost.py` checks that the committed record
  carries no rate, so the gap cannot be closed by typing a plausible number into it.
- **The teardown has never been run.** Every step is declared and checked against the
  configuration, and no step has been executed, because there is no estate. The ordering
  claim about the access connector is reasoning about how Unity Catalog deletes managed
  data and it has not been observed here.
- **None of this has been deployed.** The Lakeflow pipeline has never run,
  the grants have never been applied and the dashboard has never been opened in a SQL
  warehouse. The expectations are compared against the transform over real rows and the
  tiles are executed against the gold CSVs in SQLite, which is the strongest evidence
  this host can produce and is not the same as a run.
- **The comparison grades a rule only on rows that trip it.** Two of the seven
  expressible rules refuse anything on 2026-09, so five of them are unexercised and the
  zero disagreement figure says nothing about those five. The record names which rules
  each month put to the test.
- **A tile that runs here can still fail on Databricks.** The tiles are held to the SQL
  subset SQLite and Databricks both read, so running them locally means something, and
  nothing here checks the dialect. The typed loader fixes the comparison semantics that
  differed and it does not make SQLite into Databricks.
- **The quarantine table has no primary key.** A quarantined row never reached silver and
  has no surrogate keys, and two legs of a through flight share a carrier and a flight
  number and a date. The writer accepts duplicates where the gold writer refuses them.
- **The reach probe reads a declaration and not a workspace.** It resolves the grants this
  repository declares against the objects this repository declares. A grant applied by
  hand in a workspace, or an object created outside the DDL, is invisible to it.
- **The deploy workflow cannot run.** `.github/workflows/infra.yml` fails at its login
  step, because the federated credential it authenticates with does not exist. That is
  the correct behaviour for a project with no subscription and it is marked with a TODO
  naming what is missing.
- **The aircraft dimension ships unbuilt.** The FAA registry download answers 403 from
  this host and the older host answers 503. `dim_aircraft` holds one row, its unknown
  member, and every one of the 563,591 fact rows points at it. The star schema has an
  aircraft dimension only in the sense that the table exists and the join resolves. It
  carries no aircraft. Anything in this project that reads as a tail number analysis
  is the rotation chain built from the schedule, which needs no registry, and not this
  table. Three routes were open at the end of the week and none was chosen: land the file
  by hand into raw, find another registry source, or drop the dimension and the key with
  it. Shipping it empty is the outcome that happened rather than the one that was picked.
- **The Auto Loader read has never run.** `cloudFiles` is a Databricks source and does
  not exist in open source Spark, so `flightdelay/bronze.py` is graded as configuration
  and nothing in this repository has executed a stream. What is checked is the part that
  goes wrong without a cluster. The schema location and the checkpoint cannot be the same
  path, every column is declared a string, and the rescued column's name is compared
  against the real 110 and not assumed to be free.
- **The silver transform runs in Python and not in Spark.** The arithmetic is graded on
  563,591 real rows of one month, which is the strongest evidence available here, and it
  is not evidence that it behaves the same inside a Spark job. Moving it belongs with
  the Lakeflow pipelines.
- **One airport's offset comes from outside the data.** The route graph fixes every
  offset relative to every other and it cannot fix the absolute value, so Atlanta is
  written down as UTC minus four. Get that one number wrong and all 353 move together,
  and no check here would notice. The two identities compare differences.
- **The offsets are one per airport per month.** A month containing a daylight saving
  transition has two answers for most airports and this returns the more common one. All
  three landed months sit inside the US daylight saving period, so the assumption holds
  for them and breaks on the first March or November month landed. The guard for it is
  written and has never seen a real split, which makes it a guard on paper.
- **The checksum route trusts the archive directory.** A publisher who rebuilt an archive
  from different content produces a consistent pair of numbers and this route passes it.
  The etag comparison is the only signal and it is weaker than a check.
- **One archive is about 30 MB and expands to about 280 MB.** Three months of CSV is more
  than three quarters of a gigabyte, which is fine on a disk and is the reason the landed
  files are not committed. The manifest is committed instead.
- **The two verification modules are mutation graded and nine sites survive.**
  `flightdelay/verify.py` is 45 killed of 53 and `flightdelay/schema_probe.py` is 18 of
  19, measured against the whole suite on 2026-12-11. Every survivor has an argument and
  most have a measurement under it. Two are a read length and a slice bound that mask each
  other, so either edit alone is harmless and both together fail sixteen checks. One is a
  size guard that cannot discriminate, because the shortest possible zip is 22 bytes and
  every shorter file is already refused for not being one. The rest are a buffer size, a
  sentinel's value rather than its property, and a split bound. No other module here has
  been graded.
- **The header probe reads names and not types.** A column present and holding something
  other than what it held last month passes. The time columns now have a parser that
  refuses anything that is not a four digit local time, so the worst of this is closed on
  the columns silver reads and open on the rest.
- **Five rows a month disagree with themselves and are passed through.** Four carry an
  ActualElapsedTime inconsistent with their own arrival time and one is a 433 minute
  Dallas to Baltimore leg. They are counted and reported and they are not quarantined,
  because a row the publisher got wrong is still the publisher's row, and the
  attribution gets graded against what the publisher reported.
- **The gold tables are CSV and not Delta.** There is no Spark and no `deltalake`
  package on this host. The local tables carry the same column names and the same grain
  as the Delta tables the DDL creates, so what is deferred is the file format and not the
  model. The DDL itself has never been executed.
- **The whole month is held in memory to build the chain.** The chain pass needs every
  leg of one tail number in one place, so `build_gold.py` keeps half a million silver
  rows and sorts them. That is the honest ceiling of this script. A Spark job would not
  need it and moving the transform there is the Lakeflow line.
- **The aircraft dimension holds its unknown member and nothing else.** Every fact row
  points at that member. The dimension is declared rather than omitted so the attribution does not
  change shape when the registry lands, and the gap is visible in the data instead of
  only in this list.
- **4,744 chain discontinuities have no explanation.** A quarantined leg that flew in
  the gap accounts for 2,155 of the 6,899 and the rest are unaccounted for. The
  candidates are a carrier outside this feed and a ferry flight, and neither has been
  measured.
- **The placeholder tail list has never matched anything.** `flightdelay/gold.py` treats
  five values as meaning no registration and September contains none of them. The list
  is a guess that has not been contradicted, which is not the same as a list derived from
  the data.
- **The gold figures above are prose and not a rendered block.** The measured fence is
  rebuilt from `measurements/latest.json` line for line. The gold section is prose, so
  what grades it is thirteen figures read out of the newest `measurements/gold-*.json`
  and looked for in the section, plus a check that the section quotes no thousands
  separated number the record does not carry. That is weaker than rebuilding the text.
  A sentence can still be wrong about what a figure means, and a number under a thousand
  that is not in the spelled set is not graded at all.

## Layout

```
flightdelay/      landing client. Standard library only, because this runs before any
                  cluster exists and a dependency there would have to be installed on
                  whatever is doing the landing.
infra/            Terraform. Validated, never applied.
pipelines/        the Lakeflow module, its settings and the grant statements. All three
                  are rendered from flightdelay/ and a test fails when one goes stale.
                  None has been deployed.
warehouse/        the Databricks DDL and the dashboard's view, rendered by build_gold.py.
databricks.yml    the Asset Bundle. Serverless throughout, deployed never.
scripts/          the landing entry point, the expansion and normalisation drivers,
                  and the measurement, control, cost and validation scripts.
tests/            pytest. Every check is graded by breaking a file the way it claims to
                  catch, rather than by passing it a good one.
measurements/     committed figures, the landing manifest and the control table.
                  Counts and byte totals only. A wall time does not re-derive on
                  another machine, so it is printed and not committed.
```
