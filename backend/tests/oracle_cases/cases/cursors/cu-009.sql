-- id: cu-009
-- category: cursors
-- title: SQL%NOTFOUND after an UPDATE
-- why: Implicit cursor attributes (SQL%...) are recognised with no tested rule: review.
-- expect procedure:legacy.rename_dept: stop
-- expect table:legacy.dept: pass
-- route procedure:legacy.rename_dept: review
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE rename_dept(p_id IN NUMBER, p_name IN VARCHAR2) IS
BEGIN
  UPDATE dept SET dname = p_name WHERE dept_id = p_id;
  IF SQL%NOTFOUND THEN
    INSERT INTO dept (dept_id, dname) VALUES (p_id, p_name);
  END IF;
END rename_dept;
/
