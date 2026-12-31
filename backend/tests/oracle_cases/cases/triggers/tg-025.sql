-- id: tg-025
-- category: triggers
-- title: UPDATE OF a column list
-- why: UPDATE OF salary, dept_id fires only when one of those columns is in the SET list: updating ename does not
-- why: fire.
-- expect trigger:legacy.emp_pay_or_dept: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.emp_events: pass
-- test: {"id": "tg-025-a", "object": "trigger:legacy.emp_pay_or_dept", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 1}, "before": {"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, "after": {"emp_id": 1, "ename": "Asha V", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "UPDATE emp SET ename = 'Asha V' WHERE emp_id = 1"}
-- test: {"id": "tg-025-b", "object": "trigger:legacy.emp_pay_or_dept", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "updated": [{"key": {"emp_id": 1}, "before": {"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, "after": {"emp_id": 1, "ename": "Asha", "dept_id": 20, "mgr_id": null, "salary": 5000, "hired_on": null}}]}, {"table": "emp_events", "inserted": [{"emp_id": 1, "kind": "pay"}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "UPDATE emp SET dept_id = 20 WHERE emp_id = 1"}
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
CREATE TABLE emp_events (
  emp_id NUMBER(6),
  kind   VARCHAR2(10)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER emp_pay_or_dept
AFTER UPDATE OF salary, dept_id ON emp
FOR EACH ROW
BEGIN
  INSERT INTO emp_events (emp_id, kind) VALUES (:NEW.emp_id, 'pay');
END;
/
