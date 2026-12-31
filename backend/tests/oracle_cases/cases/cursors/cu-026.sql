-- id: cu-026
-- category: cursors
-- title: OPEN FOR a static query into a local cursor variable
-- why: OPEN rc FOR SELECT with a local SYS_REFCURSOR: a REF cursor, Gemini route.
-- expect function:legacy.first_dept_name: stop
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION first_dept_name(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  rc SYS_REFCURSOR;
  v  VARCHAR2(30);
BEGIN
  OPEN rc FOR SELECT dname FROM dept ORDER BY dept_id;
  FETCH rc INTO v;
  CLOSE rc;
  RETURN v;
END first_dept_name;
/
