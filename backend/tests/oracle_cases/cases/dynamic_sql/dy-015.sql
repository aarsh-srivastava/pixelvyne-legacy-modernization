-- id: dy-015
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE split over lines
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect procedure:legacy.split_dyn: stop
CREATE OR REPLACE PROCEDURE split_dyn IS
BEGIN
  EXECUTE
    IMMEDIATE
      'DELETE FROM stage_rows';
END split_dyn;
/
