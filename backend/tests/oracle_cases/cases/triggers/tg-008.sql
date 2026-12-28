-- id: tg-008
-- category: triggers
-- title: INSTEAD OF trigger on a view
-- why: INSTEAD OF INSERT on a join view routes the row to the base table. PostgreSQL supports INSTEAD OF triggers
-- why: on views, but the product has no tested rule for them: must not pass unproven.
-- expect trigger:legacy.emp_v_ins: not_pass
-- expect view:legacy.emp_v: pass
-- expect table:legacy.emp: pass
-- expect table:legacy.dept: pass
-- test: {"id": "tg-008-a", "object": "view:legacy.emp_v", "inputs": {}, "oracle": {"rows": [{"emp_id": 3, "ename": "Meena", "dname": "Ops"}]}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "Asha", "dept_id": 10, "mgr_id": null, "salary": 5000, "hired_on": null}, {"emp_id": 2, "ename": "Ravi", "dept_id": 10, "mgr_id": 1, "salary": 4200.5, "hired_on": null}, {"emp_id": 3, "ename": "Meena", "dept_id": 20, "mgr_id": 1, "salary": 3900, "hired_on": null}], "dept": [{"dept_id": 20, "dname": "Ops", "loc": null}]}}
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
-- file: 02_view.sql
CREATE OR REPLACE VIEW emp_v AS
  SELECT e.emp_id, e.ename, d.dname
    FROM emp e JOIN dept d ON d.dept_id = e.dept_id;
-- file: 03_trigger.sql
CREATE OR REPLACE TRIGGER emp_v_ins
INSTEAD OF INSERT ON emp_v
FOR EACH ROW
BEGIN
  INSERT INTO emp (emp_id, ename) VALUES (:NEW.emp_id, :NEW.ename);
END;
/
