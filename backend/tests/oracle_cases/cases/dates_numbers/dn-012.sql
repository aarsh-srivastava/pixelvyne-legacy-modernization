-- id: dn-012
-- category: dates_numbers
-- title: TRUNC(date, 'Q') is the first day of the quarter
-- why: TRUNC(date, 'Q') returns the first day of the calendar quarter: 2024-05-17 -> 2024-04-01.
-- expect function:legacy.quarter_start: pass
-- test: {"id": "dn-012-a", "object": "function:legacy.quarter_start", "inputs": {"p_d": {"$ts": "2024-05-17T22:10:05"}}, "oracle": {"return": {"$ts": "2024-04-01T00:00:00"}}}
-- test: {"id": "dn-012-b", "object": "function:legacy.quarter_start", "inputs": {"p_d": {"$ts": "2024-12-31T23:59:59"}}, "oracle": {"return": {"$ts": "2024-10-01T00:00:00"}}}
CREATE OR REPLACE FUNCTION quarter_start(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN TRUNC(p_d, 'Q');
END quarter_start;
/
