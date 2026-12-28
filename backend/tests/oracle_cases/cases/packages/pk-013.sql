-- id: pk-013
-- category: packages
-- title: Package spec without a body, and a caller
-- why: Without a body, calling api_pkg.ping fails in Oracle (ORA-04067 / the package body does not exist). The
-- why: caller must not pass.
-- uncertain: whether a member declared only in a spec is discovered as an object is not specified
-- expect package:legacy.api_pkg: stop
-- expect function:legacy.call_ping: not_pass
CREATE OR REPLACE PACKAGE api_pkg AS
  FUNCTION ping RETURN NUMBER;
END api_pkg;
/
CREATE OR REPLACE FUNCTION call_ping RETURN NUMBER IS
BEGIN
  RETURN api_pkg.ping;
END call_ping;
/
