-- id: cu-003
-- category: cursors
-- title: Explicit cursor with OPEN, FETCH, %NOTFOUND, CLOSE
-- why: An explicit cursor (CURSOR c IS ...) has no rule (Gemini route); with Gemini off it is not converted.
-- expect function:legacy.max_by_hand: stop
-- expect table:legacy.emp: pass
-- route function:legacy.max_by_hand: gemini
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
CREATE OR REPLACE FUNCTION max_by_hand(p_dummy IN NUMBER) RETURN NUMBER IS
  CURSOR c IS SELECT salary FROM emp;
  v_sal NUMBER;
  v_max NUMBER := 0;
BEGIN
  OPEN c;
  LOOP
    FETCH c INTO v_sal;
    EXIT WHEN c%NOTFOUND;
    IF v_sal > v_max THEN
      v_max := v_sal;
    END IF;
  END LOOP;
  CLOSE c;
  RETURN v_max;
END max_by_hand;
/
