-- id: cu-008
-- category: cursors
-- title: REF CURSOR type declared in a package spec
-- why: A strong REF CURSOR type in a package: explicit/REF cursor, not converted.
-- expect package:legacy.emp_api: stop
-- expect function:legacy.emp_api.by_dept: stop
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
CREATE OR REPLACE PACKAGE emp_api AS
  TYPE emp_rc IS REF CURSOR RETURN emp%ROWTYPE;
  FUNCTION by_dept(p_dept IN NUMBER) RETURN emp_rc;
END emp_api;
/
CREATE OR REPLACE PACKAGE BODY emp_api AS
  FUNCTION by_dept(p_dept IN NUMBER) RETURN emp_rc IS
    rc emp_rc;
  BEGIN
    OPEN rc FOR SELECT * FROM emp WHERE dept_id = p_dept;
    RETURN rc;
  END by_dept;
END emp_api;
/
