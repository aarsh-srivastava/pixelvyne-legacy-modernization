-- id: sc-016
-- category: schemas
-- title: Quoted schema name
-- why: "Hr".staff names a case-sensitive schema Hr, not HR; never guessed.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect function:legacy.quoted_schema_count: stop
CREATE OR REPLACE FUNCTION quoted_schema_count(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM "Hr".staff;
  RETURN v;
END;
/
