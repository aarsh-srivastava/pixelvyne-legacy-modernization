-- id: rt-032
-- category: routines
-- title: Procedure without parameters that deletes rows
-- why: DELETE with a WHERE clause on a date; the conversion is plain DML (supported). A row hired in 1990 is older
-- why: than ten years on any day since 2000 and a row dated 2099 is not: one row is deleted.
-- expect procedure:legacy.drop_stale: pass
-- expect table:legacy.emp: pass
-- test: {"id": "rt-032-a", "object": "procedure:legacy.drop_stale", "inputs": {}, "oracle": {"table_diffs": [{"table": "emp", "deleted": [{"emp_id": 1, "ename": "Old", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": {"$ts": "1990-01-01T00:00:00"}}]}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Old", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": {"$ts": "1990-01-01T00:00:00"}}, {"emp_id": 2, "ename": "New", "dept_id": null, "mgr_id": null, "salary": null, "hired_on": {"$ts": "2099-01-01T00:00:00"}}]}}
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
CREATE OR REPLACE PROCEDURE drop_stale IS
BEGIN
  DELETE FROM emp WHERE hired_on < ADD_MONTHS(TRUNC(SYSDATE), -120);
END drop_stale;
/
