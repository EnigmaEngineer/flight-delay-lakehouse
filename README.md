# Flight delay propagation lakehouse

Works out how much of a flight's delay was inherited from the aircraft's previous leg,
and grades that answer against the figure the carrier reported for the same flight. The
landing side runs anywhere with Python and no account.

```
python scripts/land_months.py --months 3 --through 2026-9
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

That grading has not been built yet. The column is checked for presence on every landing,
because losing it would quietly remove the only independent check this project has.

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
      v
bronze  silver  gold                                 containers exist, nothing writes yet
```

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

## Measured

Every number here is this machine today. `scripts/measure.py` produces the block and a
test rebuilds each line from `measurements/latest.json`, so the document and the record
cannot drift apart.

```
months landed                  3
archive bytes on disk          93216746
expanded csv bytes            820387379
members checked               6
members agreeing              6
  2026-07  archive 33075361  csv 286311394  ratio 8.66
  2026-08  archive 32030583  csv 275779587  ratio 8.61
  2026-09  archive 28110802  csv 258296398  ratio 9.19
header probe 2026-09        5.3 ms best of 5, 110 columns from 258296398 bytes
crc recheck 2026-09         0.54 s over 258308550 bytes, 477.0 MB per second
missing month 2026-10      status 404, 108449 bytes of text/html
```

The two costs worth comparing are the header probe and the checksum recheck. Reading the
header out of an archive costs a few milliseconds and answers whether this is the right
dataset. Recomputing every checksum costs about half a second a month and answers whether
the bytes survived. They are different questions and only one of them is cheap.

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

## Known limitations

- **The deploy workflow cannot run.** `.github/workflows/infra.yml` fails at its login
  step, because the federated credential it authenticates with does not exist. That is
  the correct behaviour for a project with no subscription and it is marked with a TODO
  naming what is missing.
- **The FAA aircraft registry is not reachable from this build host.** The registry
  download answers 403 and the older host answers 503. The aircraft dimension needs that
  file, so it is unbuilt and the route has to be settled before it is.
- **Nothing reads the landed archives yet.** Auto Loader needs a format it can open and
  the archives are zips, so an expansion step belongs between them. The containers for
  bronze and silver and gold exist and nothing writes to them.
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
  other than what it held last month passes. BTS records times as local HHMM with 2400 as
  a valid value, so the type work is where the real trouble is and it is not written yet.

## Layout

```
flightdelay/      landing client. Standard library only, because this runs before any
                  cluster exists and a dependency there would have to be installed on
                  whatever is doing the landing.
infra/            Terraform. Validated, never applied.
scripts/          the landing entry point and the measurement script.
tests/            pytest. Every check is graded by breaking a file the way it claims to
                  catch, rather than by passing it a good one.
measurements/     committed figures and the landing manifest.
```
