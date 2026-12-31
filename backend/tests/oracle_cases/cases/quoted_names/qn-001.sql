-- id: qn-001
-- category: quoted_names
-- title: Mixed-case quoted table and a function that reads it
-- why: A quoted, case-sensitive name has no safe PostgreSQL spelling the product can rely on; it is never guessed
-- why: (docs/schema-map.md): the object and what uses it go to a person.
-- expect table:legacy.customer: stop
-- expect function:legacy.customer_count: stop
-- finding function:legacy.customer_count: REVIEW_FEATURE
-- file: 01_tables.sql
CREATE TABLE "Customer" (
  cust_id NUMBER(8) PRIMARY KEY,
  name    VARCHAR2(60)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION customer_count(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM "Customer";
  RETURN v;
END;
/
