-- id: dd-030
-- category: ddl
-- title: NUMBER(1) used as a boolean
-- why: NUMBER(1) stays numeric(1): values -9..9 are allowed in both; no boolean is invented.
-- expect table:legacy.switch_t: pass
-- file: 01_tables.sql
CREATE TABLE switch_t (
  switch_id NUMBER(6) PRIMARY KEY,
  is_on     NUMBER(1) DEFAULT 0
);
