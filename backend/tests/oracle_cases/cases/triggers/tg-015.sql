-- id: tg-015
-- category: triggers
-- title: Row trigger reading its own table (mutating table)
-- why: A row-level trigger on emp that queries emp raises ORA-04091 (table is mutating) in Oracle when an UPDATE
-- why: fires it. PostgreSQL allows the query, so the converted trigger behaves differently: must not pass.
-- uncertain: the comparator has no category for ORA-04091
-- expect trigger:legacy.emp_count_check: not_pass
-- expect table:legacy.emp: pass
-- expect table:legacy.change_log: pass
-- test: {"id": "tg-015-a", "object": "trigger:legacy.emp_count_check", "inputs": {}, "oracle": {"error": {"code": "ORA-04091"}}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}, "action": "UPDATE emp SET salary = salary + 1 WHERE emp_id = 3"}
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
CREATE OR REPLACE TRIGGER emp_count_check
AFTER UPDATE ON emp
FOR EACH ROW
DECLARE
  v_n NUMBER;
BEGIN
  SELECT COUNT(*) INTO v_n FROM emp WHERE dept_id = :NEW.dept_id;
  INSERT INTO change_log (log_id, what) VALUES (:NEW.emp_id, 'dept size ' || v_n);
END;
/
