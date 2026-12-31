-- id: rt-036
-- category: routines
-- title: VARCHAR (not VARCHAR2) variable
-- why: VARCHAR is a reserved word that Oracle treats as VARCHAR2. It is not on the allow-list.
-- expect function:legacy.short_code: stop
CREATE OR REPLACE FUNCTION short_code(p_s IN VARCHAR2) RETURN VARCHAR2 IS
  v VARCHAR(10);
BEGIN
  v := UPPER(p_s);
  RETURN v;
END short_code;
/
