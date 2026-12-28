-- id: sc-006
-- category: schemas
-- title: Reference to a schema that has no uploaded objects
-- why: SELECT FROM ops.shift: OPS is not uploaded and not mapped; an external reference requires a decision.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect function:legacy.shift_count: stop
-- blocked: function:legacy.shift_count
CREATE OR REPLACE FUNCTION shift_count(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM ops.shift;
  RETURN v;
END;
/
