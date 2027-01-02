-- id: sc-021
-- category: schemas
-- title: A schema-qualified CREATE TABLE in the upload schema
-- why: CREATE TABLE legacy.region is the upload schema's table, the same as an unqualified one.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:legacy.region: pass
-- file: 01_tables.sql
CREATE TABLE legacy.region (
  region_id NUMBER(4) PRIMARY KEY,
  name      VARCHAR2(30)
);
