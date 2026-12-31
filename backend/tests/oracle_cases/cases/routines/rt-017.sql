-- id: rt-017
-- category: routines
-- title: Call to a function that is not uploaded
-- why: currency_rate is neither uploaded nor built in: the call must not be guessed (allow-list fails closed).
-- expect function:legacy.in_euro: stop
CREATE OR REPLACE FUNCTION in_euro(p_amount IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_amount * currency_rate('EUR');
END in_euro;
/
