-- id: qn-007
-- category: quoted_names
-- title: Quoted mixed-case column in an unquoted table
-- why: The column "Amount" is case-sensitive; code using it must quote it exactly. Folding it to amount is a guess
-- why: that only holds while no other column folds to the same name (see qn-008).
-- uncertain: whether folding a lone quoted mixed-case column counts as guessing is a product decision
-- expect table:legacy.payment: not_pass
-- expect function:legacy.total_paid: not_pass
-- file: 01_tables.sql
CREATE TABLE payment (
  pay_id   NUMBER(8) PRIMARY KEY,
  "Amount" NUMBER(12,2)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION total_paid(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT SUM("Amount") INTO v FROM payment;
  RETURN v;
END;
/
