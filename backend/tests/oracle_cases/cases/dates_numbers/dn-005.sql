-- id: dn-005
-- category: dates_numbers
-- title: ADD_MONTHS keeps the time of day
-- why: ADD_MONTHS keeps the time component: ADD_MONTHS(2024-01-15 08:30:00, 2) = 2024-03-15 08:30:00.
-- expect function:legacy.renewal_at: pass
-- test: {"id": "dn-005-a", "object": "function:legacy.renewal_at", "inputs": {"p_d": {"$ts": "2024-01-15T08:30:00"}}, "oracle": {"return": {"$ts": "2024-03-15T08:30:00"}}}
CREATE OR REPLACE FUNCTION renewal_at(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN ADD_MONTHS(p_d, 2);
END renewal_at;
/
