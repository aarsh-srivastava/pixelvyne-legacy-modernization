-- id: vw-018
-- category: views
-- title: View concatenating a NULL column
-- why: ename || ' (' || loc || ')' with loc NULL gives 'Sales ()' in Oracle (NULL concatenates as empty).
-- expect view:legacy.dept_caption: pass
-- expect table:legacy.dept: pass
-- test: {"id": "vw-018-a", "object": "view:legacy.dept_caption", "inputs": {}, "oracle": {"rows": [{"dept_id": 10, "caption": "Sales ()"}, {"dept_id": 20, "caption": "Ops (Pune)"}]}, "fixture_rows": {"dept": [{"dept_id": 10, "dname": "Sales", "loc": null}, {"dept_id": 20, "dname": "Ops", "loc": "Pune"}]}}
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW dept_caption AS
  SELECT dept_id, dname || ' (' || loc || ')' AS caption FROM dept;
