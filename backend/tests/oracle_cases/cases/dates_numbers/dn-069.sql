-- id: dn-069
-- category: dates_numbers
-- title: TRUNC(date) compared to a day in a loop counter
-- why: A WHILE loop adds whole days until a month-end: from 2024-02-27 there are 2 more days to 2024-02-29.
-- expect function:legacy.count_days_to_eom: pass
-- test: {"id": "dn-069-a", "object": "function:legacy.count_days_to_eom", "inputs": {"p_d": {"$ts": "2024-02-27T15:00:00"}}, "oracle": {"return": 2}}
CREATE OR REPLACE FUNCTION count_days_to_eom(p_d IN DATE) RETURN NUMBER IS
  v_day DATE;
  v_n   NUMBER := 0;
BEGIN
  v_day := TRUNC(p_d);
  WHILE v_day < LAST_DAY(TRUNC(p_d)) LOOP
    v_n := v_n + 1;
    v_day := v_day + 1;
  END LOOP;
  RETURN v_n;
END count_days_to_eom;
/
