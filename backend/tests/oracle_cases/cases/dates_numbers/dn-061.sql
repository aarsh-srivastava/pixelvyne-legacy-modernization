-- id: dn-061
-- category: dates_numbers
-- title: SYSDATE minus a hire date, in whole days, against a threshold
-- why: TRUNC(SYSDATE) - TRUNC(p_hired) is a whole NUMBER of days. For 2000-01-01 it is above 1000 on any day after
-- why: 2002, so the answer is 1 whatever the clock says. SYSDATE, TRUNC and date subtraction have rules.
-- expect function:legacy.long_service: pass
-- test: {"id": "dn-061-a", "object": "function:legacy.long_service", "inputs": {"p_hired": {"$ts": "2000-01-01T00:00:00"}}, "oracle": {"return": 1}}
CREATE OR REPLACE FUNCTION long_service(p_hired IN DATE) RETURN NUMBER IS
  v_days NUMBER;
BEGIN
  v_days := TRUNC(SYSDATE) - TRUNC(p_hired);
  IF v_days > 1000 THEN
    RETURN 1;
  END IF;
  RETURN 0;
END long_service;
/
