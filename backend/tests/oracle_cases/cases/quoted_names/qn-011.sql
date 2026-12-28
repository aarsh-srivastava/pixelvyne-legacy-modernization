-- id: qn-011
-- category: quoted_names
-- title: A column named user (reserved in both)
-- why: USER is reserved in Oracle (a quoted "USER" column is legal) and in PostgreSQL: refused (D6).
-- run: not_run
-- expect table:legacy.login_audit: stop
-- file: 01_tables.sql
CREATE TABLE login_audit (
  audit_id NUMBER(8) PRIMARY KEY,
  "USER"   VARCHAR2(30)
);
