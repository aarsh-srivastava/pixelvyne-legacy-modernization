-- id: rt-013
-- category: routines
-- title: %ROWTYPE record filled by SELECT *
-- why: SELECT * INTO a %ROWTYPE record, then a field is returned: employee 1's name is Asha.
-- expect function:legacy.name_by_row: pass
-- expect table:legacy.emp: pass
-- test: {"id": "rt-013-a", "object": "function:legacy.name_by_row", "inputs": {"p_emp_id": 1}, "oracle": {"return": "Asha"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION name_by_row(p_emp_id IN NUMBER) RETURN VARCHAR2 IS
  r emp%ROWTYPE;
BEGIN
  SELECT * INTO r FROM emp WHERE emp_id = p_emp_id;
  RETURN r.ename;
END name_by_row;
/
