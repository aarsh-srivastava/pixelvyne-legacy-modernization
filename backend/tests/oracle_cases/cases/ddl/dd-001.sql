-- id: dd-001
-- category: ddl
-- title: Plain table with NUMBER, VARCHAR2 and DATE
-- why: Types with rules (NUMBER(p,s) -> numeric, VARCHAR2 -> varchar, DATE -> timestamp(0)), a column primary key
-- why: and NOT NULL: planned and checked.
-- expect table:legacy.asset: pass
-- file: 01_tables.sql
CREATE TABLE asset (
  asset_id   NUMBER(8)     PRIMARY KEY,
  label      VARCHAR2(60)  NOT NULL,
  cost       NUMBER(12,2),
  bought_on  DATE
);
