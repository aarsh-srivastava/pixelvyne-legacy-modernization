-- id: qn-006
-- category: quoted_names
-- title: Caller of a quoted mixed-case function
-- why: A quoted, case-sensitive name has no safe PostgreSQL spelling the product can rely on; it is never guessed
-- why: (docs/schema-map.md): the object and what uses it go to a person.
-- expect function:legacy.calcfee: stop
-- expect function:legacy.fee_for: stop
CREATE OR REPLACE FUNCTION "CalcFee"(p_a IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_a * 0.02;
END;
/
CREATE OR REPLACE FUNCTION fee_for(p_a IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN "CalcFee"(p_a);
END fee_for;
/
