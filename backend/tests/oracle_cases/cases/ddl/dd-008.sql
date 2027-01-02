-- id: dd-008
-- category: ddl
-- title: CLOB and BLOB columns
-- why: CLOB holds character data and BLOB bytes: text and bytea hold every value they can hold.
-- expect table:legacy.doc_store: pass
-- file: 01_tables.sql
CREATE TABLE doc_store (
  doc_id  NUMBER(8) PRIMARY KEY,
  body    CLOB,
  scan    BLOB
);
