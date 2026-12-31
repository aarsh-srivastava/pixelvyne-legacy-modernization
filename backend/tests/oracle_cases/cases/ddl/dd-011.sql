-- id: dd-011
-- category: ddl
-- title: VARCHAR2 with CHAR length semantics
-- why: VARCHAR2(10 CHAR) counts characters on both sides; supported.
-- expect table:legacy.city: pass
-- file: 01_tables.sql
CREATE TABLE city (
  city_id NUMBER(6)          PRIMARY KEY,
  name    VARCHAR2(10 CHAR)
);
