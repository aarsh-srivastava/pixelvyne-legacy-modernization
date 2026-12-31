-- id: pk-022
-- category: packages
-- title: Local procedure inside a standalone procedure
-- why: A nested procedure in a standalone procedure: no rule for local subprograms.
-- expect procedure:legacy.outer_job: not_pass
-- expect table:legacy.dept: pass
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE outer_job(p_id IN NUMBER) IS
  PROCEDURE add_one(p_x IN NUMBER) IS
  BEGIN
    INSERT INTO dept (dept_id, dname) VALUES (p_x, 'auto');
  END add_one;
BEGIN
  add_one(p_id);
  add_one(p_id + 1);
END outer_job;
/
