-- id: ex-007
-- category: exceptions
-- title: PRAGMA EXCEPTION_INIT for a unique violation
-- why: EXCEPTION_INIT binds a name to ORA-00001. It is not on the allow-list, so the product fails closed.
-- expect procedure:legacy.add_dept_once: stop
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE add_dept_once(p_id IN NUMBER, p_name IN VARCHAR2) IS
  e_dup EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_dup, -1);
BEGIN
  INSERT INTO dept (dept_id, dname) VALUES (p_id, p_name);
EXCEPTION
  WHEN e_dup THEN
    NULL;
END add_dept_once;
/
