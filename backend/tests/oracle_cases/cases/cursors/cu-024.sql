-- id: cu-024
-- category: cursors
-- title: %ISOPEN on an explicit cursor
-- why: Explicit cursor attributes have no rule (Gemini route).
-- expect procedure:legacy.safe_close: stop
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
CREATE OR REPLACE PROCEDURE safe_close IS
  CURSOR c IS SELECT emp_id FROM emp;
BEGIN
  OPEN c;
  IF c%ISOPEN THEN
    CLOSE c;
  END IF;
END safe_close;
/
