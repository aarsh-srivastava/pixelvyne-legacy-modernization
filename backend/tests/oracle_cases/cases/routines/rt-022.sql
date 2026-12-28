-- id: rt-022
-- category: routines
-- title: Two procedures that call each other
-- why: A cycle is a warning, not a stop (DEPENDENCY_CYCLE); both are plain PL/SQL with rules.
-- expect procedure:legacy.ping: convert
-- expect procedure:legacy.pong: convert
-- finding procedure:legacy.ping: DEPENDENCY_CYCLE
CREATE OR REPLACE PROCEDURE ping(p_n IN NUMBER) IS
BEGIN
  IF p_n > 0 THEN
    pong(p_n - 1);
  END IF;
END ping;
/
CREATE OR REPLACE PROCEDURE pong(p_n IN NUMBER) IS
BEGIN
  IF p_n > 0 THEN
    ping(p_n - 1);
  END IF;
END pong;
/
