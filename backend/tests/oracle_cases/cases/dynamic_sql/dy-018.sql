-- id: dy-018
-- category: dynamic_sql
-- title: Dynamic SQL with a quoted identifier spelled in the string
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted. The
-- why: string mentions the column "Amount" quoted; nothing can be resolved from text.
-- expect function:legacy.sum_amount_dyn: stop
CREATE OR REPLACE FUNCTION sum_amount_dyn(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  EXECUTE IMMEDIATE 'SELECT SUM("Amount") FROM payments' INTO v;
  RETURN v;
END sum_amount_dyn;
/
