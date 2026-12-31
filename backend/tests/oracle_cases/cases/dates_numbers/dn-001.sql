-- id: dn-001
-- category: dates_numbers
-- title: LAST_DAY keeps the time of day
-- why: Oracle's LAST_DAY returns the last day of the month of its argument with the same time of day: LAST_DAY of
-- why: 2024-02-10 13:45:00 is 2024-02-29 13:45:00 (2024 is a leap year). LAST_DAY has a rule.
-- expect function:legacy.month_end_of: pass
-- route function:legacy.month_end_of: rules
-- test: {"id": "dn-001-a", "object": "function:legacy.month_end_of", "inputs": {"p_d": {"$ts": "2024-02-10T13:45:00"}}, "oracle": {"return": {"$ts": "2024-02-29T13:45:00"}}}
CREATE OR REPLACE FUNCTION month_end_of(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN LAST_DAY(p_d);
END month_end_of;
/
