-- id: sc-009
-- category: schemas
-- title: schema.package.member call across schemas
-- why: legacy.pay calls hr.hr_pkg.bonus: a package of another schema. Only upload-schema routines convert, so the
-- why: member needs a person and the caller is blocked.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect package:hr.hr_pkg: stop
-- expect function:hr.hr_pkg.bonus: stop
-- expect function:legacy.pay: stop
-- dep: function:legacy.pay -> function:hr.hr_pkg.bonus
CREATE OR REPLACE PACKAGE hr.hr_pkg AS
  FUNCTION bonus(p_base IN NUMBER) RETURN NUMBER;
END hr_pkg;
/
CREATE OR REPLACE PACKAGE BODY hr.hr_pkg AS
  FUNCTION bonus(p_base IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_base * 0.1;
  END bonus;
END hr_pkg;
/
CREATE OR REPLACE FUNCTION pay(p_base IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_base + hr.hr_pkg.bonus(p_base);
END pay;
/
