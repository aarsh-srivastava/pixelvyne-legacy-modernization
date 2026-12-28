-- id: dd-015
-- category: ddl
-- title: BINARY_DOUBLE and FLOAT columns
-- why: BINARY_DOUBLE is IEEE double; FLOAT(126) is a decimal NUMBER in Oracle, not a binary float. Mapping FLOAT to
-- why: double precision would change values.
-- uncertain: whether these types have rules
-- expect table:legacy.sensor: not_pass
-- file: 01_tables.sql
CREATE TABLE sensor (
  sensor_id NUMBER(8) PRIMARY KEY,
  reading   BINARY_DOUBLE,
  gain      FLOAT(126)
);
