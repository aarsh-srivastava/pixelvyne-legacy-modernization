-- id: cu-013
-- category: cursors
-- title: UPDATE ... WHERE CURRENT OF
-- why: WHERE CURRENT OF needs an explicit FOR UPDATE cursor: Gemini route, not converted.
-- expect procedure:legacy.cap_salaries: stop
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
CREATE OR REPLACE PROCEDURE cap_salaries(p_cap IN NUMBER) IS
  CURSOR c IS SELECT salary FROM emp FOR UPDATE OF salary;
BEGIN
  FOR r IN c LOOP
    IF r.salary > p_cap THEN
      UPDATE emp SET salary = p_cap WHERE CURRENT OF c;
    END IF;
  END LOOP;
END cap_salaries;
/
