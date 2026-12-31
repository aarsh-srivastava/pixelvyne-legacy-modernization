-- id: rt-006
-- category: routines
-- title: IF / ELSIF / ELSE grading
-- why: Score 90 or more is A, 75 or more B, otherwise C; a NULL score fails every comparison and falls to C.
-- expect function:legacy.grade_for: pass
-- test: {"id": "rt-006-a", "object": "function:legacy.grade_for", "inputs": {"p_score": 90}, "oracle": {"return": "A"}}
-- test: {"id": "rt-006-b", "object": "function:legacy.grade_for", "inputs": {"p_score": 80}, "oracle": {"return": "B"}}
-- test: {"id": "rt-006-c", "object": "function:legacy.grade_for", "inputs": {"p_score": null}, "oracle": {"return": "C"}}
CREATE OR REPLACE FUNCTION grade_for(p_score IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  IF p_score >= 90 THEN
    RETURN 'A';
  ELSIF p_score >= 75 THEN
    RETURN 'B';
  ELSE
    RETURN 'C';
  END IF;
END grade_for;
/
