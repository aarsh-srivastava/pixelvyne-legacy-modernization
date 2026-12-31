-- id: dn-058
-- category: dates_numbers
-- title: COUNT on no rows is 0, not NO_DATA_FOUND
-- why: SELECT COUNT(*) INTO always returns one row: 0 when nothing matches.
-- expect function:legacy.count_in_dept: pass
-- expect table:legacy.emp: pass
-- test: {"id": "dn-058-a", "object": "function:legacy.count_in_dept", "inputs": {"p_dept": 1}, "oracle": {"return": 0}}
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
CREATE OR REPLACE FUNCTION count_in_dept(p_dept IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM emp WHERE dept_id = p_dept;
  RETURN v;
END count_in_dept;
/
