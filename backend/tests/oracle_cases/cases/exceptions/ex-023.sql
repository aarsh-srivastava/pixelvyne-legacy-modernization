-- id: ex-023
-- category: exceptions
-- title: RAISE_APPLICATION_ERROR caught through EXCEPTION_INIT
-- why: Both RAISE_APPLICATION_ERROR (Gemini route) and EXCEPTION_INIT (not on the allow-list) keep it from
-- why: conversion.
-- expect function:legacy.guarded_rate: stop
CREATE OR REPLACE FUNCTION guarded_rate(p_rate IN NUMBER) RETURN NUMBER IS
  e_bad_rate EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_bad_rate, -20010);
BEGIN
  IF p_rate > 1 THEN
    RAISE_APPLICATION_ERROR(-20010, 'rate above 100%');
  END IF;
  RETURN p_rate;
EXCEPTION
  WHEN e_bad_rate THEN
    RETURN 1;
END guarded_rate;
/
