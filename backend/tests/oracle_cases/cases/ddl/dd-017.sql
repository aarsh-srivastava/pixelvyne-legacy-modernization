-- id: dd-017
-- category: ddl
-- title: Column-level UNIQUE
-- why: UNIQUE on a column is planned and compared.
-- expect table:legacy.user_acct: pass
-- file: 01_tables.sql
CREATE TABLE user_acct (
  acct_id NUMBER(8)    PRIMARY KEY,
  login   VARCHAR2(30) UNIQUE NOT NULL
);
