-- id: dn-050
-- category: dates_numbers
-- title: DATE BETWEEN excludes later times on the last day
-- why: hired_on BETWEEN DATE '2024-03-01' AND DATE '2024-03-31' excludes 2024-03-31 10:00 (later than midnight). Of
-- why: the three rows only the one on 2024-03-01 09:00 and the one on 2024-03-31 00:00 count: 2.
-- expect function:legacy.hired_in_march: pass
-- expect table:legacy.emp: pass
-- test: {"id": "dn-050-a", "object": "function:legacy.hired_in_march", "inputs": {"p_dummy": 0}, "oracle": {"return": 2}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "A", "hired_on": {"$ts": "2024-03-01T09:00:00"}}, {"emp_id": 2, "ename": "B", "hired_on": {"$ts": "2024-03-31T00:00:00"}}, {"emp_id": 3, "ename": "C", "hired_on": {"$ts": "2024-03-31T10:00:00"}}]}}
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
CREATE OR REPLACE FUNCTION hired_in_march(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM emp
   WHERE hired_on BETWEEN DATE '2024-03-01' AND DATE '2024-03-31';
  RETURN v;
END hired_in_march;
/
