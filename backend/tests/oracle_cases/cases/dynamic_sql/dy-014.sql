-- id: dy-014
-- category: dynamic_sql
-- title: Lower-case execute immediate
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- why: Detection must not depend on letter case.
-- expect procedure:legacy.lower_case_dyn: stop
CREATE OR REPLACE PROCEDURE lower_case_dyn IS
BEGIN
  execute immediate 'delete from stage_rows';
END lower_case_dyn;
/
