-- id: dn-006
-- category: dates_numbers
-- title: DATE plus a whole number of days
-- why: DATE + n adds n days: 2024-02-26 + 7 = 2024-03-04 (leap day counted).
-- expect function:legacy.due_date: pass
-- test: {"id": "dn-006-a", "object": "function:legacy.due_date", "inputs": {"p_d": {"$ts": "2024-02-26T10:00:00"}}, "oracle": {"return": {"$ts": "2024-03-04T10:00:00"}}}
CREATE OR REPLACE FUNCTION due_date(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN p_d + 7;
END due_date;
/
