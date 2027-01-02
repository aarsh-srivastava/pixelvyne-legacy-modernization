-- id: dn-048
-- category: dates_numbers
-- title: Comparing a DATE column with a string literal
-- why: hired_on > '01-JAN-2024' converts the literal with NLS_DATE_FORMAT (and NLS_DATE_LANGUAGE for JAN): the
-- why: result depends on session settings, so it must stop, as TRUNC(d, 'DAY') does.
-- uncertain: depends on NLS_DATE_FORMAT and NLS_DATE_LANGUAGE
-- expect function:legacy.hired_this_year: stop
-- expect table:legacy.emp: pass
-- dep: function:legacy.hired_this_year -> table:legacy.emp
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
CREATE OR REPLACE FUNCTION hired_this_year(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM emp WHERE hired_on > '01-JAN-2024';
  RETURN v;
END hired_this_year;
/
