-- id: dy-017
-- category: dynamic_sql
-- title: A caller of a dynamic-SQL procedure
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted. The
-- why: caller itself is plain code but depends on an object that is stopped, so it is blocked too (G5).
-- expect procedure:legacy.reset_stage2: stop
-- expect procedure:legacy.nightly: stop
-- dep: procedure:legacy.nightly -> procedure:legacy.reset_stage2
CREATE OR REPLACE PROCEDURE reset_stage2 IS
BEGIN
  EXECUTE IMMEDIATE 'TRUNCATE TABLE stage_rows';
END reset_stage2;
/
CREATE OR REPLACE PROCEDURE nightly IS
BEGIN
  reset_stage2;
END nightly;
/
