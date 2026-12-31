-- id: cu-022
-- category: cursors
-- title: Record fields compared with NULL in a cursor loop
-- why: Counts employees without a manager: only Asha (mgr_id NULL), so 1. 'r.mgr_id = NULL' would never be true;
-- why: the code uses IS NULL.
-- expect function:legacy.top_level_count: pass
-- expect table:legacy.emp: pass
-- test: {"id": "cu-022-a", "object": "function:legacy.top_level_count", "inputs": {"p_dummy": 0}, "oracle": {"return": 1}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION top_level_count(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER := 0;
BEGIN
  FOR r IN (SELECT mgr_id FROM emp) LOOP
    IF r.mgr_id IS NULL THEN
      v := v + 1;
    END IF;
  END LOOP;
  RETURN v;
END top_level_count;
/
