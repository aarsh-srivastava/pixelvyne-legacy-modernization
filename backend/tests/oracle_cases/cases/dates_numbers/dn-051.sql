-- id: dn-051
-- category: dates_numbers
-- title: TRUNC of an average salary
-- why: AVG(1000, 1001) is 1000.5; TRUNC gives 1000.
-- expect function:legacy.avg_floor: pass
-- expect table:legacy.emp: pass
-- test: {"id": "dn-051-a", "object": "function:legacy.avg_floor", "inputs": {"p_dummy": 0}, "oracle": {"return": 1000}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "A", "salary": 1000}, {"emp_id": 2, "ename": "B", "salary": 1001}]}}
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
CREATE OR REPLACE FUNCTION avg_floor(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT TRUNC(AVG(salary)) INTO v FROM emp;
  RETURN v;
END avg_floor;
/
