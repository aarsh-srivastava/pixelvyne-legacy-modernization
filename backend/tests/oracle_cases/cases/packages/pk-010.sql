-- id: pk-010
-- category: packages
-- title: Cursor declared in a package spec
-- why: A package-level cursor keeps its open state per session: explicit cursor and package state, not converted.
-- expect package:legacy.cur_pkg: stop
-- expect function:legacy.cur_pkg.first_emp: stop
-- expect table:legacy.emp: pass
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
CREATE OR REPLACE PACKAGE cur_pkg AS
  CURSOR c_emps IS SELECT ename FROM emp ORDER BY emp_id;
  FUNCTION first_emp RETURN VARCHAR2;
END cur_pkg;
/
CREATE OR REPLACE PACKAGE BODY cur_pkg AS
  FUNCTION first_emp RETURN VARCHAR2 IS
    v VARCHAR2(40);
  BEGIN
    OPEN c_emps;
    FETCH c_emps INTO v;
    CLOSE c_emps;
    RETURN v;
  END first_emp;
END cur_pkg;
/
