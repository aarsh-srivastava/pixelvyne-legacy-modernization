-- id: ex-027
-- category: exceptions
-- title: A caught failure keeps the block's earlier changes
-- why: The UPDATE succeeds, then the INSERT fails with DUP_VAL_ON_INDEX, which the same block handles. Oracle rolls
-- why: back only the failing statement, so the raise to 5100 stays. PL/pgSQL rolls back the whole block when a
-- why: handler catches an error, so the UPDATE would be lost.
-- expect procedure:legacy.raise_and_add: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-027-a", "object": "procedure:legacy.raise_and_add", "inputs": {"p_emp_id": 1}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 1}, "before": {"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, "after": {"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5100, "hired_on": null}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE PROCEDURE raise_and_add(p_emp_id IN NUMBER) IS
BEGIN
  UPDATE emp SET salary = salary + 100 WHERE emp_id = p_emp_id;
  INSERT INTO emp (emp_id, ename) VALUES (p_emp_id, 'Copy');
EXCEPTION
  WHEN DUP_VAL_ON_INDEX THEN
    NULL;
END raise_and_add;
/
