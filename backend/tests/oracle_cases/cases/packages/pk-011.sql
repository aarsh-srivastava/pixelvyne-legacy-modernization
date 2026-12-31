-- id: pk-011
-- category: packages
-- title: Record type declared in the spec
-- why: A RECORD type in the spec used as a member's variable: there is no rule for package types, so it must not
-- why: pass unproven.
-- expect package:legacy.rec_pkg: stop
-- expect function:legacy.rec_pkg.describe: not_pass
CREATE OR REPLACE PACKAGE rec_pkg AS
  TYPE money_t IS RECORD (amount NUMBER, cur VARCHAR2(3));
  FUNCTION describe(p_amount IN NUMBER) RETURN VARCHAR2;
END rec_pkg;
/
CREATE OR REPLACE PACKAGE BODY rec_pkg AS
  FUNCTION describe(p_amount IN NUMBER) RETURN VARCHAR2 IS
    m money_t;
  BEGIN
    m.amount := p_amount;
    m.cur := 'INR';
    RETURN m.cur || m.amount;
  END describe;
END rec_pkg;
/
