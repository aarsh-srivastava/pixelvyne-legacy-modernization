-- id: dn-075
-- category: dates_numbers
-- title: Text from a NUMBER(10,2) column has no trailing zeros
-- why: The salary 5000 of a NUMBER(10,2) column concatenates as '5000' in Oracle, not '5000.00'.
-- expect function:legacy.salary_text: pass
-- expect table:legacy.emp: pass
-- test: {"id": "dn-075-a", "object": "function:legacy.salary_text", "inputs": {"p_id": 1}, "oracle": {"return": "Pay 5000"}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}]}}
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
CREATE OR REPLACE FUNCTION salary_text(p_id IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(60);
BEGIN
  SELECT 'Pay ' || salary INTO v FROM emp WHERE emp_id = p_id;
  RETURN v;
END salary_text;
/
