-- id: qn-005
-- category: quoted_names
-- title: Mixed-case quoted function name
-- why: A quoted, case-sensitive name has no safe PostgreSQL spelling the product can rely on; it is never guessed
-- why: (docs/schema-map.md): the object and what uses it go to a person.
-- expect function:legacy.gettotal: stop
CREATE OR REPLACE FUNCTION "GetTotal"(p_a IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_a * 2;
END;
/
