-- id: dy-012
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE with RETURNING INTO
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect function:legacy.insert_dyn_returning: stop
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION insert_dyn_returning(p_id IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(30);
BEGIN
  EXECUTE IMMEDIATE 'INSERT INTO dept (dept_id, dname) VALUES (:1, ''New'') RETURNING dname INTO :2' USING p_id RETURNING INTO v;
  RETURN v;
END insert_dyn_returning;
/
