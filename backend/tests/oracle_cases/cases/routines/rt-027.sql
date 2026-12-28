-- id: rt-027
-- category: routines
-- title: INSERT ... RETURNING INTO
-- why: RETURNING ... INTO gives back the inserted value; PostgreSQL has the same clause. Supported plain DML.
-- why: PixelVyne has no rule for it yet and says so: a coverage gap, stopped like every other missing rule.
-- expect function:legacy.add_and_echo: stop
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION add_and_echo(p_id IN NUMBER, p_name IN VARCHAR2) RETURN VARCHAR2 IS
  v_name dept.dname%TYPE;
BEGIN
  INSERT INTO dept (dept_id, dname) VALUES (p_id, UPPER(p_name)) RETURNING dname INTO v_name;
  RETURN v_name;
END add_and_echo;
/
