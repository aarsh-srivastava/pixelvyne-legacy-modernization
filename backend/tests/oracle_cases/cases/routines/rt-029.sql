-- id: rt-029
-- category: routines
-- title: MERGE upsert
-- why: MERGE has no rule (Gemini route); with Gemini off it is not converted.
-- expect procedure:legacy.upsert_dept: stop
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE upsert_dept(p_id IN NUMBER, p_name IN VARCHAR2) IS
BEGIN
  MERGE INTO dept d
  USING (SELECT p_id AS dept_id, p_name AS dname FROM dual) s
  ON (d.dept_id = s.dept_id)
  WHEN MATCHED THEN UPDATE SET d.dname = s.dname
  WHEN NOT MATCHED THEN INSERT (dept_id, dname) VALUES (s.dept_id, s.dname);
END upsert_dept;
/
