-- id: dn-011
-- category: dates_numbers
-- title: TRUNC(date, 'YYYY') is 1 January
-- why: TRUNC(date, 'YYYY') returns 1 January of the year at midnight.
-- expect function:legacy.year_start: pass
-- test: {"id": "dn-011-a", "object": "function:legacy.year_start", "inputs": {"p_d": {"$ts": "2024-05-17T22:10:05"}}, "oracle": {"return": {"$ts": "2024-01-01T00:00:00"}}}
CREATE OR REPLACE FUNCTION year_start(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN TRUNC(p_d, 'YYYY');
END year_start;
/
