-- id: dd-028
-- category: ddl
-- title: NOT NULL with a named constraint
-- why: CONSTRAINT nn NOT NULL is ordinary NOT NULL.
-- expect table:legacy.named_nn: pass
-- file: 01_tables.sql
CREATE TABLE named_nn (
  nn_id NUMBER(8) PRIMARY KEY,
  label VARCHAR2(20) CONSTRAINT named_nn_label_nn NOT NULL
);
