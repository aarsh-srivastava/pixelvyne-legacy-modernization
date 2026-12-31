-- id: dy-001
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE of a fixed DDL string
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted. A
-- why: TRUNCATE also commits in Oracle.
-- expect procedure:legacy.reset_stage: stop
-- route procedure:legacy.reset_stage: review
-- finding procedure:legacy.reset_stage: REVIEW_FEATURE
CREATE OR REPLACE PROCEDURE reset_stage IS
BEGIN
  EXECUTE IMMEDIATE 'TRUNCATE TABLE stage_rows';
END reset_stage;
/
