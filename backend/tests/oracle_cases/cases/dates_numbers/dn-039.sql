-- id: dn-039
-- category: dates_numbers
-- title: GREATEST with a NULL argument
-- why: Oracle's GREATEST returns NULL when any argument is NULL; PostgreSQL ignores NULLs. The product keeps
-- why: GREATEST as an unresolved semantic risk (allow_list.UNRESOLVED): it must be flagged and must not pass
-- why: silently.
-- expect function:legacy.best_score: not_pass
-- finding function:legacy.best_score: SEMANTIC_RISK
CREATE OR REPLACE FUNCTION best_score(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN GREATEST(p_a, p_b);
END best_score;
/
