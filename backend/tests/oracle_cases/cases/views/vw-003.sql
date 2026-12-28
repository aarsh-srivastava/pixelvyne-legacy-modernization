-- id: vw-003
-- category: views
-- title: Oracle (+) outer join
-- why: The (+) operator has no rule (Gemini route): not converted with Gemini off.
-- expect view:legacy.emp_dept_plus: stop
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- route view:legacy.emp_dept_plus: gemini
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);

CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW emp_dept_plus AS
  SELECT e.emp_id, d.dname
    FROM emp e, dept d
   WHERE d.dept_id(+) = e.dept_id;
