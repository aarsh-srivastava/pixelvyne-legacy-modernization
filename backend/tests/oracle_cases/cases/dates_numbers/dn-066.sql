-- id: dn-066
-- category: dates_numbers
-- title: Nested NVL and DECODE in a SELECT
-- why: DECODE(NVL(dept_id, 0), 0, 'none', 'set') counts the employees without a department: rows with NULL dept_id
-- why: become 0 and map to 'none'. Two of three fixture rows.
-- expect function:legacy.unassigned: pass
-- expect table:legacy.emp: pass
-- test: {"id": "dn-066-a", "object": "function:legacy.unassigned", "inputs": {"p_dummy": 0}, "oracle": {"return": 2}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "A", "dept_id": null}, {"emp_id": 2, "ename": "B", "dept_id": 0}, {"emp_id": 3, "ename": "C", "dept_id": 30}]}}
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
CREATE OR REPLACE FUNCTION unassigned(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM emp WHERE DECODE(NVL(dept_id, 0), 0, 'none', 'set') = 'none';
  RETURN v;
END unassigned;
/
