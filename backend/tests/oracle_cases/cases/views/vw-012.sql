-- id: vw-012
-- category: views
-- title: View WITH READ ONLY
-- why: WITH READ ONLY forbids DML through the view; a plain PostgreSQL view over one table is auto-updatable, so
-- why: behaviour differs: must not pass silently.
-- expect view:legacy.emp_ro: not_pass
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
CREATE OR REPLACE VIEW emp_ro AS
  SELECT emp_id, ename FROM emp
  WITH READ ONLY;
