-- id: dd-010
-- category: ddl
-- title: RAW column
-- why: RAW(16) holds bytes; without a type rule the planner refuses the table.
-- uncertain: whether RAW has a type rule
-- expect table:legacy.token_raw: not_pass
-- file: 01_tables.sql
CREATE TABLE token_raw (
  token_id NUMBER(8) PRIMARY KEY,
  hash     RAW(16)
);
