-- id: ex-006
-- category: exceptions
-- title: User-defined exception that escapes
-- why: An unhandled user-defined exception reaches the caller as ORA-06510 (unhandled user-defined exception). No
-- why: PostgreSQL error category matches it in the product's comparator.
-- uncertain: how a converted user exception should compare with ORA-06510 is not defined by the product
-- expect function:legacy.strict_amount: not_pass
CREATE OR REPLACE FUNCTION strict_amount(p_amount IN NUMBER) RETURN NUMBER IS
  e_negative EXCEPTION;
BEGIN
  IF p_amount < 0 THEN
    RAISE e_negative;
  END IF;
  RETURN p_amount;
END strict_amount;
/
