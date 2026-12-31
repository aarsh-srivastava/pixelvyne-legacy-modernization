-- id: qn-013
-- category: quoted_names
-- title: Quoted name only inside a string
-- why: A message that mentions "Customer" in a string does not use the table; DBMS_OUTPUT is absent, so this is a
-- why: plain function (rules) and must still convert: 'see "Customer"'.
-- expect function:legacy.hint_text: pass
-- test: {"id": "qn-013-a", "object": "function:legacy.hint_text", "inputs": {"p_dummy": 0}, "oracle": {"return": "see \"Customer\""}}
CREATE OR REPLACE FUNCTION hint_text(p_dummy IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN 'see "Customer"';
END;
/
