-- id: cu-012
-- category: cursors
-- title: EXIT from a cursor FOR loop after the first match
-- why: Highest-paid first; EXIT after the first row: 'Asha'.
-- expect function:legacy.top_name: pass
-- expect table:legacy.emp: pass
-- test: {"id": "cu-012-a", "object": "function:legacy.top_name", "inputs": {"p_dummy": 0}, "oracle": {"return": "Asha"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION top_name(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(40);
BEGIN
  FOR r IN (SELECT ename FROM emp ORDER BY salary DESC) LOOP
    v := r.ename;
    EXIT;
  END LOOP;
  RETURN v;
END top_name;
/
