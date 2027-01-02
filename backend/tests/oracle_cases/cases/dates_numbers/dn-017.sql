-- id: dn-017
-- category: dates_numbers
-- title: ROUND(date, 'YYYY') rounds up from 1 July
-- why: ROUND(date, 'YYYY') rounds up on July 1: 2024-07-01 -> 2025-01-01, 2024-06-30 -> 2024-01-01.
-- expect function:legacy.nearest_year: pass
-- test: {"id": "dn-017-a", "object": "function:legacy.nearest_year", "inputs": {"p_d": {"$ts": "2024-07-01T00:00:00"}}, "oracle": {"return": {"$ts": "2025-01-01T00:00:00"}}}
-- test: {"id": "dn-017-b", "object": "function:legacy.nearest_year", "inputs": {"p_d": {"$ts": "2024-06-30T00:00:00"}}, "oracle": {"return": {"$ts": "2024-01-01T00:00:00"}}}
CREATE OR REPLACE FUNCTION nearest_year(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN ROUND(p_d, 'YYYY');
END nearest_year;
/
