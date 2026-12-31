-- id: sc-014
-- category: schemas
-- title: Same function name in two schemas
-- why: legacy.headcount and hr.headcount are two objects; the legacy one converts, the hr one is outside the upload
-- why: schema and needs a person.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect function:legacy.headcount: pass
-- expect function:hr.headcount: stop
-- test: {"id": "sc-014-a", "object": "function:legacy.headcount", "inputs": {"p_dummy": 0}, "oracle": {"return": 10}}
CREATE OR REPLACE FUNCTION headcount(p_dummy IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN 10;
END;
/
CREATE OR REPLACE FUNCTION hr.headcount(p_dummy IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN 20;
END;
/
