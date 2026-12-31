-- id: dd-012
-- category: ddl
-- title: CHAR column
-- why: CHAR(3) maps to char(3); the type is supported (padding risks are found in code).
-- expect table:legacy.currency: pass
-- file: 01_tables.sql
CREATE TABLE currency (
  code CHAR(3) PRIMARY KEY,
  name VARCHAR2(30)
);
