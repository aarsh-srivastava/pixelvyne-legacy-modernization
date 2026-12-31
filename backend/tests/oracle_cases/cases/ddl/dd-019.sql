-- id: dd-019
-- category: ddl
-- title: Index-organized table
-- why: ORGANIZATION INDEX changes storage only; the columns and key are ordinary.
-- expect table:legacy.lookup_iot: pass
-- file: 01_tables.sql
CREATE TABLE lookup_iot (
  code  VARCHAR2(10) PRIMARY KEY,
  label VARCHAR2(40)
) ORGANIZATION INDEX;
