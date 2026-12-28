-- id: ex-015
-- category: exceptions
-- title: DUP_VAL_ON_INDEX caught in a procedure
-- why: Inserting an existing key raises DUP_VAL_ON_INDEX; the handler sets p_status to 'dup' and the table is
-- why: unchanged.
-- expect procedure:legacy.try_add_dept: pass
-- expect table:legacy.dept: pass
-- test: {"id": "ex-015-a", "object": "procedure:legacy.try_add_dept", "inputs": {"p_id": 10, "p_name": "Ops"}, "oracle": {"out": {"p_status": "dup"}}, "fixture_rows": {"dept": [{"dept_id": 10, "dname": "Sales", "loc": null}]}}
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE try_add_dept(p_id IN NUMBER, p_name IN VARCHAR2, p_status OUT VARCHAR2) IS
BEGIN
  INSERT INTO dept (dept_id, dname) VALUES (p_id, p_name);
  p_status := 'added';
EXCEPTION
  WHEN DUP_VAL_ON_INDEX THEN
    p_status := 'dup';
END try_add_dept;
/
