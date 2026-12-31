-- id: qn-010
-- category: quoted_names
-- title: A column named like a PostgreSQL-only reserved word
-- why: offset is not reserved in Oracle but is reserved in PostgreSQL; the planner refuses such names (D6) rather
-- why: than quoting them, so the table and its reader cannot pass and the run does not start.
-- run: not_run
-- expect table:legacy.page_cfg: stop
-- expect function:legacy.page_offset: stop
-- file: 01_tables.sql
CREATE TABLE page_cfg (
  cfg_id NUMBER(6) PRIMARY KEY,
  offset NUMBER(6)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION page_offset(p_id IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT offset INTO v FROM page_cfg WHERE cfg_id = p_id;
  RETURN v;
END;
/
