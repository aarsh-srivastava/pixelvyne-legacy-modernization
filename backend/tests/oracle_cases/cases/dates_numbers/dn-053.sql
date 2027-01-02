-- id: dn-053
-- category: dates_numbers
-- title: AVG of whole numbers is a decimal
-- why: AVG over NUMBER(6) values 1 and 2 is 1.5 in Oracle.
-- expect function:legacy.avg_dept: pass
-- expect table:legacy.emp: pass
-- test: {"id": "dn-053-a", "object": "function:legacy.avg_dept", "inputs": {"p_dummy": 0}, "oracle": {"return": 1.5}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "A", "dept_id": 1}, {"emp_id": 2, "ename": "B", "dept_id": 2}]}}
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
CREATE OR REPLACE FUNCTION avg_dept(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT AVG(dept_id) INTO v FROM emp;
  RETURN v;
END avg_dept;
/
