-- id: sc-019
-- category: schemas
-- title: Two Oracle schemas mapped to the same PostgreSQL schema
-- why: legacy -> public and hr -> public would put legacy.staff and hr.staff in one place; the map must be refused
-- why: or the clash stopped, never merged. Refusing the map is the safe answer.
-- schema_map: {"legacy": "public", "hr": "public"}
-- input: refused
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
CREATE TABLE staff (
  staff_id NUMBER(6) PRIMARY KEY
);
