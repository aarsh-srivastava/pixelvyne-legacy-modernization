-- id: rt-022
-- category: routines
-- title: Two procedures that call each other
-- why: A cycle is a warning, not a stop (DEPENDENCY_CYCLE); both are plain PL/SQL with rules. ping(3) calls
-- why: pong(2), ping(1), pong(0) and ends without any effect.
-- expect procedure:legacy.ping: pass
-- expect procedure:legacy.pong: convert
-- finding procedure:legacy.ping: DEPENDENCY_CYCLE
-- test: {"id": "rt-022-a", "object": "procedure:legacy.ping", "inputs": {"p_n": 3}, "oracle": {"out": {}}}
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
