-- id: vw-020
-- category: views
-- title: View with CASE and a comparison on an empty string
-- why: CASE WHEN loc = '' THEN 'blank' ELSE 'set' END: in Oracle loc = '' is never true, so every row is 'set',
-- why: also where loc is NULL.
-- expect view:legacy.loc_state: pass
-- expect table:legacy.dept: pass
-- test: {"id": "vw-020-a", "object": "view:legacy.loc_state", "inputs": {}, "oracle": {"rows": [{"dept_id": 10, "state": "set"}, {"dept_id": 20, "state": "set"}]}, "fixture_rows": {"dept": [{"dept_id": 10, "dname": "Sales", "loc": null}, {"dept_id": 20, "dname": "Ops", "loc": "Pune"}]}}
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW loc_state AS
  SELECT dept_id, CASE WHEN loc = '' THEN 'blank' ELSE 'set' END AS state FROM dept;
