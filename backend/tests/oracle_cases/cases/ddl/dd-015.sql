-- id: dd-015
-- category: ddl
-- title: BINARY_DOUBLE and FLOAT columns
-- why: BINARY_DOUBLE is IEEE double (0.1 + 0.2 is not 0.3, NaN and Infinity exist); FLOAT(126) is a decimal NUMBER
-- why: in Oracle, not a binary float. Only double precision keeps BINARY_DOUBLE's arithmetic, and numeric keeps
-- why: FLOAT(126)'s.
-- expect table:legacy.sensor: not_pass
-- file: 01_tables.sql
CREATE TABLE sensor (
  sensor_id NUMBER(8) PRIMARY KEY,
  reading   BINARY_DOUBLE,
  gain      FLOAT(126)
);
