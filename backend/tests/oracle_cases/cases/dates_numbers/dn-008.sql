-- id: dn-008
-- category: dates_numbers
-- title: DATE minus DATE is a number of days, with fractions
-- why: Subtracting two DATEs gives a NUMBER of days: 2024-03-01 - 2024-02-01 = 29; 2024-01-02 18:00 - 2024-01-01
-- why: 06:00 = 1.5.
-- expect function:legacy.days_between: pass
-- test: {"id": "dn-008-a", "object": "function:legacy.days_between", "inputs": {"p_from": {"$ts": "2024-02-01T00:00:00"}, "p_to": {"$ts": "2024-03-01T00:00:00"}}, "oracle": {"return": 29}}
-- test: {"id": "dn-008-b", "object": "function:legacy.days_between", "inputs": {"p_from": {"$ts": "2024-01-01T06:00:00"}, "p_to": {"$ts": "2024-01-02T18:00:00"}}, "oracle": {"return": 1.5}}
CREATE OR REPLACE FUNCTION days_between(p_from IN DATE, p_to IN DATE) RETURN NUMBER IS
BEGIN
  RETURN p_to - p_from;
END days_between;
/
