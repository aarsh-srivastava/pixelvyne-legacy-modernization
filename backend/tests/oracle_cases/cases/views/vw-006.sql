-- id: vw-006
-- category: views
-- title: INTERSECT view
-- why: INTERSECT is recognised with no tested rule: review.
-- expect view:legacy.staffed_depts: stop
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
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
CREATE OR REPLACE VIEW staffed_depts AS
  SELECT dept_id FROM dept
  INTERSECT
  SELECT dept_id FROM emp;
