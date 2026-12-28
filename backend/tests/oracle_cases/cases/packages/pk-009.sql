-- id: pk-009
-- category: packages
-- title: Private helper in the body, not in the spec
-- why: clean is declared only in the body (private) and used by the public member: label(' x ') = 'X'. Both are
-- why: members of the package.
-- expect package:legacy.text_pkg: stop
-- expect function:legacy.text_pkg.clean: convert
-- expect function:legacy.text_pkg.label: pass
-- test: {"id": "pk-009-a", "object": "function:legacy.text_pkg.label", "inputs": {"p_s": "x"}, "oracle": {"return": "X"}}
CREATE OR REPLACE PACKAGE text_pkg AS
  FUNCTION label(p_s IN VARCHAR2) RETURN VARCHAR2;
END text_pkg;
/
CREATE OR REPLACE PACKAGE BODY text_pkg AS
  FUNCTION clean(p_s IN VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN UPPER(p_s);
  END clean;
  FUNCTION label(p_s IN VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN clean(p_s);
  END label;
END text_pkg;
/
