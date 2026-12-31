-- id: qn-022
-- category: quoted_names
-- title: Quoted column alias in a view
-- why: SELECT ename AS "Employee Name": the view exposes a case-sensitive column with a space. PostgreSQL keeps a
-- why: quoted alias exactly, so the same column name must come out. (The harness folds column names of both sides,
-- why: so the test proves the rows, not the spelling.)
-- expect table:legacy.emp: pass
-- expect view:legacy.emp_labels: pass
-- test: {"id": "qn-022-a", "object": "view:legacy.emp_labels", "inputs": {}, "oracle": {"rows": [{"emp_id": 1, "employee name": "Asha"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha"}]}}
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
CREATE OR REPLACE VIEW emp_labels AS
  SELECT emp_id, ename AS "Employee Name" FROM emp;
