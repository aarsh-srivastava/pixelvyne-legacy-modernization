-- id: dn-057
-- category: dates_numbers
-- title: NOT IN with a NULL in the list returns no rows
-- why: dept_id NOT IN (subquery) is never true when the subquery returns a NULL: the count is 0.
-- expect function:legacy.orphans: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- test: {"id": "dn-057-a", "object": "function:legacy.orphans", "inputs": {"p_dummy": 0}, "oracle": {"return": 0}, "fixture_rows": {"dept": [{"dept_id": 10, "dname": "X"}, {"dept_id": 20, "dname": "Y"}], "emp": [{"emp_id": 1, "ename": "A", "dept_id": 10}, {"emp_id": 2, "ename": "B", "dept_id": null}]}}
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);

CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION orphans(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM dept WHERE dept_id NOT IN (SELECT dept_id FROM emp);
  RETURN v;
END orphans;
/
