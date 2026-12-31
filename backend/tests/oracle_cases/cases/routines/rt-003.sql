-- id: rt-003
-- category: routines
-- title: Procedure with two OUT parameters
-- why: The procedure returns the name and salary of employee 3 through OUT parameters: Meena, 3900.
-- expect procedure:legacy.emp_card: pass
-- expect table:legacy.emp: pass
-- test: {"id": "rt-003-a", "object": "procedure:legacy.emp_card", "inputs": {"p_emp_id": 3}, "oracle": {"out": {"p_name": "Meena", "p_salary": 3900}}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE PROCEDURE emp_card(p_emp_id IN NUMBER, p_name OUT VARCHAR2, p_salary OUT NUMBER) IS
BEGIN
  SELECT ename, salary INTO p_name, p_salary FROM emp WHERE emp_id = p_emp_id;
END emp_card;
/
