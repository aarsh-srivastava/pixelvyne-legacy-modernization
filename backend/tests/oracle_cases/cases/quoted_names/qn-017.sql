-- id: qn-017
-- category: quoted_names
-- title: Quoted mixed-case view over a plain table
-- why: A quoted, case-sensitive name has no safe PostgreSQL spelling the product can rely on; it is never guessed
-- why: (docs/schema-map.md): the object and what uses it go to a person.
-- expect table:legacy.emp: pass
-- expect view:legacy.activestaff: stop
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW "ActiveStaff" AS
  SELECT emp_id, ename FROM emp WHERE salary > 0;
