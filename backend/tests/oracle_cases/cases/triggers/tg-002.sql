-- id: tg-002
-- category: triggers
-- title: BEFORE INSERT trigger stamps SYSDATE
-- why: :NEW.hired_on := SYSDATE when not given. A stamped value holds the clock and is left out of the comparison;
-- why: a given date is kept.
-- expect trigger:legacy.emp_hire_stamp: pass
-- expect table:legacy.emp: pass
-- test: {"id": "tg-002-a", "object": "trigger:legacy.emp_hire_stamp", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 6, "ename": "Tara", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": null}]}]}, "action": "INSERT INTO emp (emp_id, ename, hired_on) VALUES (6, 'Tara', NULL)", "masked": {"emp": ["hired_on"]}}
-- test: {"id": "tg-002-b", "object": "trigger:legacy.emp_hire_stamp", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "inserted": [{"emp_id": 6, "ename": "Tara", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": {"$ts": "2024-01-05T00:00:00"}}]}]}, "action": "INSERT INTO emp (emp_id, ename, hired_on) VALUES (6, 'Tara', DATE '2024-01-05')"}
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
CREATE OR REPLACE TRIGGER emp_hire_stamp
BEFORE INSERT ON emp
FOR EACH ROW
BEGIN
  IF :NEW.hired_on IS NULL THEN
    :NEW.hired_on := SYSDATE;
  END IF;
END;
/
