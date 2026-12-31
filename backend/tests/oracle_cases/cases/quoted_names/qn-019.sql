-- id: qn-019
-- category: quoted_names
-- title: Unquoted mixed-case writing is not case-sensitive
-- why: Emp_Id and EMP_ID written without quotes are the same identifier; mixed letter case in unquoted code is
-- why: harmless. 3 rows -> 3.
-- expect table:legacy.emp: pass
-- expect function:legacy.count_emps: pass
-- test: {"id": "qn-019-a", "object": "function:legacy.count_emps", "inputs": {"p_dummy": 0}, "oracle": {"return": 3}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "x"}, {"emp_id": 2, "ename": "x"}, {"emp_id": 3, "ename": "x"}]}}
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
CREATE OR REPLACE FUNCTION Count_Emps(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(Emp_Id) INTO v FROM Emp;
  RETURN v;
END Count_Emps;
/
