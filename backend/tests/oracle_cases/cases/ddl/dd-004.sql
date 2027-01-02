-- id: dd-004
-- category: ddl
-- title: Literal DEFAULT values
-- why: DEFAULT 'N' and DEFAULT 0 are literals: planned and compared.
-- expect table:legacy.flagged: pass
-- file: 01_tables.sql
CREATE TABLE flagged (
  flag_id NUMBER(8)   PRIMARY KEY,
  active  VARCHAR2(1) DEFAULT 'N' NOT NULL,
  score   NUMBER(5)   DEFAULT 0
);
