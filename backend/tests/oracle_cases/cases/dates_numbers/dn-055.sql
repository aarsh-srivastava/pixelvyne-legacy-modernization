-- id: dn-055
-- category: dates_numbers
-- title: An empty string into a NOT NULL column fails
-- why: '' is NULL in Oracle, so inserting it into a NOT NULL column raises ORA-01400 and inserts nothing.
-- expect procedure:legacy.add_dept: pass
-- expect table:legacy.dept: pass
-- test: {"id": "dn-055-a", "object": "procedure:legacy.add_dept", "inputs": {"p_id": 50, "p_name": ""}, "oracle": {"error": {"code": "ORA-01400"}}}
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE add_dept(p_id IN NUMBER, p_name IN VARCHAR2) IS
BEGIN
  INSERT INTO dept (dept_id, dname) VALUES (p_id, p_name);
END add_dept;
/
