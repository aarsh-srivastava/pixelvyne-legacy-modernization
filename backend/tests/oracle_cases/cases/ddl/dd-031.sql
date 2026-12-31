-- id: dd-031
-- category: ddl
-- title: Table created with CREATE TABLE AS SELECT
-- why: CREATE TABLE ... AS SELECT takes its columns from a query; the DDL reader has no column list to plan from.
-- why: Must not pass silently; a table that cannot be planned is missing, so the run does not start.
-- run: not_run
-- expect table:legacy.dept_copy: not_pass
-- expect table:legacy.dept_src: pass
-- file: 01_tables.sql
CREATE TABLE dept_src (
  dept_id NUMBER(4) PRIMARY KEY,
  dname   VARCHAR2(30)
);
CREATE TABLE dept_copy AS SELECT dept_id, dname FROM dept_src;
