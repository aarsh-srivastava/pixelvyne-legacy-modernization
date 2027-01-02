-- id: ex-025
-- category: exceptions
-- title: Unhandled NO_DATA_FOUND in a procedure leaves earlier changes to the caller
-- why: The UPDATE runs, then SELECT INTO fails; the error reaches the caller (ORA-01403). Statement-level rollback
-- why: undoes only the failed call's work when called from a client; the test compares the error only.
-- expect procedure:legacy.move_and_read: pass
-- expect table:legacy.emp: pass
-- test: {"id": "ex-025-a", "object": "procedure:legacy.move_and_read", "inputs": {"p_emp_id": 1}, "oracle": {"error": {"code": "ORA-01403"}}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE PROCEDURE move_and_read(p_emp_id IN NUMBER, p_out OUT VARCHAR2) IS
BEGIN
  UPDATE emp SET dept_id = 30 WHERE emp_id = p_emp_id;
  SELECT ename INTO p_out FROM emp WHERE emp_id = p_emp_id + 1000;
END move_and_read;
/
