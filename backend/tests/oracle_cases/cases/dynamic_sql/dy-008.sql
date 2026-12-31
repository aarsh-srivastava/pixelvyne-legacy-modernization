-- id: dy-008
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE of an anonymous block
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect procedure:legacy.run_block: stop
CREATE OR REPLACE PROCEDURE run_block(p_proc IN VARCHAR2) IS
BEGIN
  EXECUTE IMMEDIATE 'BEGIN ' || p_proc || '; END;';
END run_block;
/
