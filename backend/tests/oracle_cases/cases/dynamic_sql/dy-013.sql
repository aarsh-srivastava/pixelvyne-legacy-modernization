-- id: dy-013
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE of ALTER SESSION
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted. ALTER
-- why: SESSION changes NLS settings for everything after it in the session.
-- expect procedure:legacy.set_nls: stop
CREATE OR REPLACE PROCEDURE set_nls IS
BEGIN
  EXECUTE IMMEDIATE 'ALTER SESSION SET NLS_DATE_FORMAT = ''YYYY-MM-DD''';
END set_nls;
/
