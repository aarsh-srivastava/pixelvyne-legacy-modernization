-- id: qn-003
-- category: quoted_names
-- title: Quoted lower-case table is not the same as the unquoted one
-- why: "orders" (quoted lower case) and ORDERS (unquoted) are two different tables in Oracle, but both fold to
-- why: orders in PostgreSQL. The product's rule for tables stops every quoted case-sensitive name, this one too,
-- why: although "orders" alone would be PostgreSQL's orders. (There is no such rule for columns: qn-007, qn-015.)
-- uncertain: how the parser names a quoted lower-case table (its id folds to orders either way)
-- expect table:legacy.orders: not_pass
-- expect function:legacy.lower_orders: stop
-- file: 01_tables.sql
CREATE TABLE "orders" (
  order_id NUMBER(8) PRIMARY KEY
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION lower_orders(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM "orders";
  RETURN v;
END;
/
