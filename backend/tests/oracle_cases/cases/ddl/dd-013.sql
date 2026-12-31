-- id: dd-013
-- category: ddl
-- title: NUMBER without precision
-- why: NUMBER stays numeric (D4): supported.
-- expect table:legacy.measure: pass
-- file: 01_tables.sql
CREATE TABLE measure (
  measure_id NUMBER(8) PRIMARY KEY,
  value      NUMBER
);
