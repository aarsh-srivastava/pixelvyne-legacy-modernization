-- id: cu-002
-- category: cursors
-- title: Cursor FOR loop with ORDER BY builds an ordered list
-- why: Names in department 10 ordered by name, joined with commas: 'Asha,Ravi'. Order is part of the result.
-- expect function:legacy.dept_names: pass
-- expect table:legacy.emp: pass
-- test: {"id": "cu-002-a", "object": "function:legacy.dept_names", "inputs": {"p_dept": 10}, "oracle": {"return": "Asha,Ravi"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
-- test: {"id": "cu-002-b", "object": "function:legacy.dept_names", "inputs": {"p_dept": 99}, "oracle": {"return": null}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION dept_names(p_dept IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(400);
BEGIN
  FOR r IN (SELECT ename FROM emp WHERE dept_id = p_dept ORDER BY ename) LOOP
    IF v IS NOT NULL THEN
      v := v || ',';
    END IF;
    v := v || r.ename;
  END LOOP;
  RETURN v;
END dept_names;
/
