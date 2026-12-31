-- id: cu-010
-- category: cursors
-- title: Cursor FOR loop over a join
-- why: Employees with their department name for location 'Pune': one row, so the result is 'Meena@Ops'.
-- expect function:legacy.pune_staff: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- dep: function:legacy.pune_staff -> table:legacy.emp
-- dep: function:legacy.pune_staff -> table:legacy.dept
-- test: {"id": "cu-010-a", "object": "function:legacy.pune_staff", "inputs": {"p_loc": "Pune"}, "oracle": {"return": "Meena@Ops"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}], "dept": [{"dept_id": 10, "dname": "Sales", "loc": "Delhi"}, {"dept_id": 20, "dname": "Ops", "loc": "Pune"}]}}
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
CREATE OR REPLACE FUNCTION pune_staff(p_loc IN VARCHAR2) RETURN VARCHAR2 IS
  v VARCHAR2(400);
BEGIN
  FOR r IN (SELECT e.ename, d.dname FROM emp e JOIN dept d ON d.dept_id = e.dept_id WHERE d.loc = p_loc) LOOP
    v := v || r.ename || '@' || r.dname;
  END LOOP;
  RETURN v;
END pune_staff;
/
