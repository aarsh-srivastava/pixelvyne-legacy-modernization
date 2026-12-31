-- id: dy-002
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE with USING binds
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect procedure:legacy.set_salary_dyn: stop
-- expect table:legacy.emp: pass
-- finding procedure:legacy.set_salary_dyn: ANALYSIS_INCOMPLETE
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
CREATE OR REPLACE PROCEDURE set_salary_dyn(p_id IN NUMBER, p_salary IN NUMBER) IS
BEGIN
  EXECUTE IMMEDIATE 'UPDATE emp SET salary = :1 WHERE emp_id = :2' USING p_salary, p_id;
END set_salary_dyn;
/
