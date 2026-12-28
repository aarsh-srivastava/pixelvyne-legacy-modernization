-- id: dd-026
-- category: ddl
-- title: Table with a separate CREATE INDEX
-- why: A non-unique index changes no behaviour.
-- expect table:legacy.indexed_t: pass
-- file: 01_tables.sql
CREATE TABLE indexed_t (
  row_id NUMBER(8) PRIMARY KEY,
  code   VARCHAR2(10)
);
CREATE INDEX indexed_t_code_ix ON indexed_t (code);
