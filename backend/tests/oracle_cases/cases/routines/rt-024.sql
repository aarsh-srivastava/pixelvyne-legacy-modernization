-- id: rt-024
-- category: routines
-- title: A table name inside a string is not a dependency
-- why: The message text mentions emp_archive, which is not a table in the upload; a string is not a reference.
-- expect function:legacy.archive_note: pass
-- nodep: function:legacy.archive_note -> unresolved:emp_archive
-- test: {"id": "rt-024-a", "object": "function:legacy.archive_note", "inputs": {"p_n": 3}, "oracle": {"return": "moved 3 rows to emp_archive"}}
CREATE OR REPLACE FUNCTION archive_note(p_n IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN 'moved ' || p_n || ' rows to emp_archive';
END archive_note;
/
