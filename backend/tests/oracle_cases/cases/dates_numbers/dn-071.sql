-- id: dn-071
-- category: dates_numbers
-- title: Difference of two truncated dates
-- why: TRUNC(a) - TRUNC(b) is a whole NUMBER of days: 2024-01-05 minus 2024-01-01 is 4 whatever the times.
-- expect function:legacy.nights: pass
-- test: {"id": "dn-071-a", "object": "function:legacy.nights", "inputs": {"p_in": {"$ts": "2024-01-01T18:00:00"}, "p_out": {"$ts": "2024-01-05T10:00:00"}}, "oracle": {"return": 4}}
CREATE OR REPLACE FUNCTION nights(p_in IN DATE, p_out IN DATE) RETURN NUMBER IS
BEGIN
  RETURN TRUNC(p_out) - TRUNC(p_in);
END nights;
/
