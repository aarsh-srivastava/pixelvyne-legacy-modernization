-- id: dd-014
-- category: ddl
-- title: TIMESTAMP and TIMESTAMP WITH TIME ZONE
-- why: Fractional seconds and time zones: TIMESTAMP(6) -> timestamp(6), TIMESTAMP WITH TIME ZONE keeps the zone in
-- why: Oracle but PostgreSQL timestamptz stores an instant only; it must not pass silently.
-- uncertain: whether timestamptz counts as equivalent for the product
-- expect table:legacy.event_ts: not_pass
-- file: 01_tables.sql
CREATE TABLE event_ts (
  event_id NUMBER(8) PRIMARY KEY,
  at_local TIMESTAMP(6),
  at_zone  TIMESTAMP WITH TIME ZONE
);
