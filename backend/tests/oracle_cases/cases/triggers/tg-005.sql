-- id: tg-005
-- category: triggers
-- title: Statement-level AFTER DELETE trigger
-- why: No FOR EACH ROW: the trigger fires once per DELETE statement, even when it deletes several rows or none.
-- why: Deleting department 10's two employees writes exactly one log row (log_id 1 is the only row: the trigger
-- why: computes it as NVL(MAX)+1 over an empty log).
-- expect trigger:legacy.emp_delete_log: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.change_log: pass
-- test: {"id": "tg-005-a", "object": "trigger:legacy.emp_delete_log", "inputs": {}, "oracle": {"table_diffs": [{"table": "change_log", "inserted": [{"log_id": 1, "what": "emp delete"}]}, {"table": "emp", "deleted": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "DELETE FROM emp WHERE dept_id = 10"}
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
CREATE TABLE change_log (
  log_id NUMBER(10) PRIMARY KEY,
  what   VARCHAR2(40)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER emp_delete_log
AFTER DELETE ON emp
DECLARE
  v_next NUMBER;
BEGIN
  SELECT NVL(MAX(log_id), 0) + 1 INTO v_next FROM change_log;
  INSERT INTO change_log (log_id, what) VALUES (v_next, 'emp delete');
END;
/
