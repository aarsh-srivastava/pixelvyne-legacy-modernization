-- id: sc-012
-- category: schemas
-- title: A view joining two schemas
-- why: legacy.staff_depts joins hr.staff and legacy.dept; both are mapped. Plain join (rules).
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect table:legacy.dept: pass
-- expect view:legacy.staff_depts: pass
-- dep: view:legacy.staff_depts -> table:hr.staff
-- dep: view:legacy.staff_depts -> table:legacy.dept
-- test: {"id": "sc-012-a", "object": "view:legacy.staff_depts", "inputs": {}, "oracle": {"rows": [{"staff_id": 1, "name": "A", "dname": "Ops"}]}, "fixture_rows": {"hr.staff": [{"staff_id": 1, "name": "A", "dept_id": 20}, {"staff_id": 2, "name": "B", "dept_id": null}], "dept": [{"dept_id": 20, "dname": "Ops", "loc": null}]}}
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);

CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW staff_depts AS
  SELECT s.staff_id, s.name, d.dname
    FROM hr.staff s JOIN dept d ON d.dept_id = s.dept_id;
