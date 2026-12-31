-- id: cu-015
-- category: cursors
-- title: ROWNUM top-N over an ordered subquery in a cursor loop
-- why: SELECT * FROM (... ORDER BY salary DESC) WHERE ROWNUM <= 2 is the top-N pattern with a rule: 'Asha,Ravi,'.
-- expect function:legacy.top2: pass
-- expect table:legacy.emp: pass
-- test: {"id": "cu-015-a", "object": "function:legacy.top2", "inputs": {"p_dummy": 0}, "oracle": {"return": "Asha,Ravi,"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION top2(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(400);
BEGIN
  FOR r IN (SELECT ename FROM (SELECT ename FROM emp ORDER BY salary DESC) WHERE ROWNUM <= 2) LOOP
    v := v || r.ename || ',';
  END LOOP;
  RETURN v;
END top2;
/
