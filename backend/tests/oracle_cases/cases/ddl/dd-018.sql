-- id: dd-018
-- category: ddl
-- title: Global temporary table
-- why: CREATE GLOBAL TEMPORARY TABLE ... ON COMMIT DELETE ROWS: per-session rows. The parser does not find global
-- why: temporary tables (known defect, listed in pull request #55): it must at least not pass.
-- uncertain: known defect: the parser may not discover it at all
-- expect table:legacy.gtt_work: not_pass
-- file: 01_tables.sql
CREATE GLOBAL TEMPORARY TABLE gtt_work (
  work_id NUMBER(8),
  payload VARCHAR2(100)
) ON COMMIT DELETE ROWS;
