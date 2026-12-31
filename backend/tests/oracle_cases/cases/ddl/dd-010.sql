-- id: dd-010
-- category: ddl
-- title: RAW column
-- why: RAW(16) refuses more than 16 bytes (ORA-12899). bytea holds the same values but accepts any length, so the
-- why: planned column is more permissive than Oracle's and nothing notes it.
-- uncertain: a lost length limit is only noted for VARCHAR2 (D3); whether RAW(n) to bytea is acceptable is a product
-- uncertain: decision
-- expect table:legacy.token_raw: not_pass
-- file: 01_tables.sql
CREATE TABLE token_raw (
  token_id NUMBER(8) PRIMARY KEY,
  hash     RAW(16)
);
