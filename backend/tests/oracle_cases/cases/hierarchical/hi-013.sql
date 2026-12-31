-- id: hi-013
-- category: hierarchical
-- title: The words CONNECT BY in a message string
-- why: Strings are masked: a message mentioning CONNECT BY is not a hierarchical query. 'CONNECT BY is not used'.
-- expect function:legacy.hier_note: pass
-- test: {"id": "hi-013-a", "object": "function:legacy.hier_note", "inputs": {"p_dummy": 0}, "oracle": {"return": "CONNECT BY is not used"}}
CREATE OR REPLACE FUNCTION hier_note(p_dummy IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN 'CONNECT BY is not used';
END hier_note;
/
