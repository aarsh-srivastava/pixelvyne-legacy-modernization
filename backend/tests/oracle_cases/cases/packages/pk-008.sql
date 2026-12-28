-- id: pk-008
-- category: packages
-- title: Package initialisation section sets state
-- why: The body's BEGIN section runs once per session and sets g_start; members reading it depend on session state.
-- expect package:legacy.session_pkg: stop
-- expect function:legacy.session_pkg.started_at: stop
CREATE OR REPLACE PACKAGE session_pkg AS
  FUNCTION started_at RETURN DATE;
END session_pkg;
/
CREATE OR REPLACE PACKAGE BODY session_pkg AS
  g_start DATE;
  FUNCTION started_at RETURN DATE IS
  BEGIN
    RETURN g_start;
  END started_at;
BEGIN
  g_start := SYSDATE;
END session_pkg;
/
