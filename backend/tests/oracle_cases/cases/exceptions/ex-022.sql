-- id: ex-022
-- category: exceptions
-- title: Exception declared in a package spec
-- why: pay_errors.e_frozen is a package-level exception; the product has no rule for exceptions declared in a
-- why: package spec and must not guess what the reference is.
-- expect package:legacy.pay_errors: stop
-- expect procedure:legacy.freeze_check: not_pass
CREATE OR REPLACE PACKAGE pay_errors AS
  e_frozen EXCEPTION;
END pay_errors;
/
CREATE OR REPLACE PROCEDURE freeze_check(p_flag IN NUMBER) IS
BEGIN
  IF p_flag = 1 THEN
    RAISE pay_errors.e_frozen;
  END IF;
END freeze_check;
/
