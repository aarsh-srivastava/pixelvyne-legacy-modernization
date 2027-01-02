-- id: cu-017
-- category: cursors
-- title: ROWNUM <= n with ORDER BY at the same level
-- why: WHERE ROWNUM <= 2 ORDER BY salary DESC numbers the rows before sorting: not the top-N pattern, review.
-- expect function:legacy.wrong_top2: stop
-- expect table:legacy.emp: pass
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
CREATE OR REPLACE FUNCTION wrong_top2(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER := 0;
BEGIN
  FOR r IN (SELECT salary FROM emp WHERE ROWNUM <= 2 ORDER BY salary DESC) LOOP
    v := v + r.salary;
  END LOOP;
  RETURN v;
END wrong_top2;
/
