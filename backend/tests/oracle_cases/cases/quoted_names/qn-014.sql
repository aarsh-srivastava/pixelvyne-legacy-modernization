-- id: qn-014
-- category: quoted_names
-- title: Quoted name inside a string while a quoted table is uploaded
-- why: The upload declares "Customer", and a function returns a string naming it: code outside could run that text.
-- why: The product stops it (24 Dec rule, QUOTED_NAME 'names in a string').
-- expect table:legacy.customer: stop
-- expect function:legacy.hint_text2: stop
-- file: 01_tables.sql
CREATE TABLE "Customer" (
  cust_id NUMBER(8) PRIMARY KEY
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION hint_text2(p_dummy IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN 'SELECT * FROM "Customer"';
END;
/
