-- id: tg-006
-- category: triggers
-- title: INSERTING / UPDATING / DELETING in one trigger
-- why: One row trigger on three events uses the conditional predicates to write the action name; a plain construct
-- why: with :NEW/:OLD rules. Inserting employee 7 logs 'I'.
-- expect trigger:legacy.emp_any_change: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.emp_events: pass
-- test: {"id": "tg-006-a", "object": "trigger:legacy.emp_any_change", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 7, "ename": "Lata", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": null}]}, {"table": "emp_events", "inserted": [{"emp_id": 7, "kind": "I"}]}]}, "action": "INSERT INTO emp (emp_id, ename) VALUES (7, 'Lata')"}
-- test: {"id": "tg-006-b", "object": "trigger:legacy.emp_any_change", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "deleted": [{"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, {"table": "emp_events", "inserted": [{"emp_id": 3, "kind": "D"}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "DELETE FROM emp WHERE emp_id = 3"}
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
  kind   VARCHAR2(1)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER emp_any_change
AFTER INSERT OR UPDATE OR DELETE ON emp
FOR EACH ROW
DECLARE
  v_kind VARCHAR2(1);
BEGIN
  IF INSERTING THEN
    v_kind := 'I';
  ELSIF UPDATING THEN
    v_kind := 'U';
  ELSE
    v_kind := 'D';
  END IF;
  INSERT INTO emp_events (emp_id, kind) VALUES (NVL(:NEW.emp_id, :OLD.emp_id), v_kind);
END;
/
