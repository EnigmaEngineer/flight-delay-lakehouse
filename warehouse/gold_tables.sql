CREATE SCHEMA IF NOT EXISTS flightdelay.gold;

CREATE TABLE IF NOT EXISTS flightdelay.gold.dim_date (
  date_key    INT NOT NULL COMMENT 'yyyymmdd as an integer, which sorts and joins',
  full_date   DATE COMMENT 'the date itself, because date_key is not a date',
  year        SMALLINT COMMENT 'calendar year',
  month       TINYINT COMMENT 'calendar month',
  day_of_week TINYINT COMMENT '1 is Monday, matching isoweekday',
  is_weekend  BOOLEAN COMMENT 'Saturday or Sunday, for load profile questions'
)
USING DELTA
COMMENT 'Grain: one row per calendar date present in the batch';

CREATE TABLE IF NOT EXISTS flightdelay.gold.dim_airport (
  airport_key        INT NOT NULL COMMENT 'surrogate, assigned in code order',
  iata_code          STRING COMMENT 'the code the feed uses',
  utc_offset_minutes SMALLINT COMMENT 'solved from the publisher''s own schedule, not from a timezone table',
  offset_source      STRING COMMENT 'solved or anchor. The anchor is the one offset nothing grades'
)
USING DELTA
COMMENT 'Grain: one row per airport code appearing as an origin or a destination';

CREATE TABLE IF NOT EXISTS flightdelay.gold.dim_carrier (
  carrier_key INT NOT NULL COMMENT 'surrogate, assigned in code order',
  iata_code   STRING COMMENT 'Reporting_Airline as delivered'
)
USING DELTA
COMMENT 'Grain: one row per reporting carrier in the batch';

CREATE TABLE IF NOT EXISTS flightdelay.gold.dim_aircraft (
  aircraft_key INT NOT NULL COMMENT 'surrogate. Only the unknown member today',
  tail_number  STRING COMMENT 'registration as the feed reports it',
  manufacturer STRING COMMENT 'from the FAA registry. No source, see the README',
  model        STRING COMMENT 'from the FAA registry. No source, see the README',
  year_built   SMALLINT COMMENT 'from the FAA registry. No source, see the README'
)
USING DELTA
COMMENT 'Grain: one row per tail number, once a registry source exists';

CREATE TABLE IF NOT EXISTS flightdelay.gold.fact_flight_leg (
  leg_id                STRING NOT NULL COMMENT 'carrier, flight number, date and origin. See the grain note in this module',
  date_key              INT COMMENT 'dim_date',
  origin_airport_key    INT COMMENT 'dim_airport',
  dest_airport_key      INT COMMENT 'dim_airport',
  carrier_key           INT COMMENT 'dim_carrier',
  aircraft_key          INT COMMENT 'dim_aircraft. Unknown on every row today',
  tail_number           STRING COMMENT 'kept on the fact as a degenerate dimension',
  sched_dep_utc         TIMESTAMP COMMENT 'scheduled departure as an instant',
  dep_utc               TIMESTAMP COMMENT 'actual departure as an instant',
  arr_utc               TIMESTAMP COMMENT 'actual arrival as an instant',
  block_minutes         INT COMMENT 'arrival instant minus departure instant',
  dep_delay_minutes     INT COMMENT 'the publisher''s DepDelay',
  arr_delay_minutes     INT COMMENT 'the publisher''s ArrDelay',
  late_aircraft_minutes DOUBLE COMMENT 'the carrier''s own attribution. The grading reads this and the model never does',
  inbound_leg_id        STRING COMMENT 'the previous leg of this aircraft. See inbound_status',
  inbound_status        STRING COMMENT 'why there is no inbound. See flightdelay.gold',
  ground_minutes        INT COMMENT 'inbound arrival to this departure. Negative when they overlap'
)
USING DELTA
COMMENT 'Grain: one scheduled flight leg';

CREATE VIEW IF NOT EXISTS flightdelay.gold.quarantine_flight_leg AS
SELECT
  code,
  reason,
  flight_date,
  carrier,
  flight_number,
  tail_number,
  origin,
  dest
FROM flightdelay.quarantine.flight_leg;
