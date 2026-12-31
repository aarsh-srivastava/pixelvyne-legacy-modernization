-- id: dy-004
-- category: dynamic_sql
-- title: Table name built by concatenation
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted. The
-- why: table name comes from a parameter: no dependency can be known.
-- expect procedure:legacy.drop_partition_table: stop
CREATE OR REPLACE PROCEDURE drop_partition_table(p_suffix IN VARCHAR2) IS
BEGIN
  EXECUTE IMMEDIATE 'DROP TABLE sales_' || p_suffix;
END drop_partition_table;
/
