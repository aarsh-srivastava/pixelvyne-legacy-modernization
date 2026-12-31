-- id: dn-039
-- category: dates_numbers
-- title: GREATEST with a NULL argument
-- why: Oracle's GREATEST returns NULL when any argument is NULL; PostgreSQL ignores NULLs. The product keeps
-- why: GREATEST as an unresolved semantic risk (allow_list.UNRESOLVED): it must be flagged. GREATEST(5, NULL) is
-- why: NULL.
-- expect function:legacy.best_score: pass
-- finding function:legacy.best_score: SEMANTIC_RISK
-- test: {"id": "dn-039-a", "object": "function:legacy.best_score", "inputs": {"p_a": 5, "p_b": null}, "oracle": {"return": null}}
-- test: {"id": "dn-039-b", "object": "function:legacy.best_score", "inputs": {"p_a": 5, "p_b": 7}, "oracle": {"return": 7}}
CREATE OR REPLACE FUNCTION best_score(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN GREATEST(p_a, p_b);
END best_score;
/
