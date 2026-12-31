-- id: cu-011
-- category: cursors
-- title: Nested cursor FOR loops
-- why: For each department (10, 20) count its employees with an inner loop: '10:2;20:1;'.
-- expect function:legacy.dept_counts: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- test: {"id": "cu-011-a", "object": "function:legacy.dept_counts", "inputs": {"p_dummy": 0}, "oracle": {"return": "10:2;20:1;"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}], "dept": [{"dept_id": 10, "dname": "Sales", "loc": null}, {"dept_id": 20, "dname": "Ops", "loc": null}]}}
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
CREATE OR REPLACE FUNCTION dept_counts(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(400);
  n NUMBER;
BEGIN
  FOR d IN (SELECT dept_id FROM dept ORDER BY dept_id) LOOP
    n := 0;
    FOR e IN (SELECT emp_id FROM emp WHERE dept_id = d.dept_id) LOOP
      n := n + 1;
    END LOOP;
    v := v || d.dept_id || ':' || n || ';';
  END LOOP;
  RETURN v;
END dept_counts;
/
