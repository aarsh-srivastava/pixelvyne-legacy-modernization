-- id: tg-011
-- category: triggers
-- title: Trigger calling an uploaded procedure
-- why: The trigger calls note_change(:NEW.emp_id); it depends on the procedure. Inserting employee 9 writes (9,
-- why: 'new').
-- expect trigger:legacy.emp_note_trg: pass
-- expect procedure:legacy.note_change: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.emp_events: pass
-- dep: trigger:legacy.emp_note_trg -> procedure:legacy.note_change
-- test: {"id": "tg-011-b", "object": "procedure:legacy.note_change", "inputs": {"p_emp_id": 4}, "oracle": {"table_diffs": [{"table": "emp_events", "inserted": [{"emp_id": 4, "kind": "new"}]}]}}
-- test: {"id": "tg-011-a", "object": "trigger:legacy.emp_note_trg", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 9, "ename": "Om", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": null}]}, {"table": "emp_events", "inserted": [{"emp_id": 9, "kind": "new"}]}]}, "action": "INSERT INTO emp (emp_id, ename) VALUES (9, 'Om')"}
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
-- file: 02_proc.sql
CREATE OR REPLACE PROCEDURE note_change(p_emp_id IN NUMBER) IS
BEGIN
  INSERT INTO emp_events (emp_id, kind) VALUES (p_emp_id, 'new');
END note_change;
/
-- file: 03_trigger.sql
CREATE OR REPLACE TRIGGER emp_note_trg
AFTER INSERT ON emp
FOR EACH ROW
BEGIN
  note_change(:NEW.emp_id);
END;
/
