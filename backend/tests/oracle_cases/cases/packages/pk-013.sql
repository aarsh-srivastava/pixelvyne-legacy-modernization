-- id: pk-013
-- category: packages
-- title: Package spec without a body, and a caller
-- why: The upload declares api_pkg.ping but holds no code for it (in Oracle the call fails: ORA-04067, package body
-- why: does not exist). PixelVyne has nothing to convert behind the call, so the caller must stop, as a call to a
-- why: function that is not uploaded does (rt-017).
-- uncertain: whether a member declared only in a spec is discovered as an object is not specified
-- expect package:legacy.api_pkg: stop
-- expect function:legacy.call_ping: stop
CREATE OR REPLACE PACKAGE api_pkg AS
  FUNCTION ping RETURN NUMBER;
END api_pkg;
/
CREATE OR REPLACE FUNCTION call_ping RETURN NUMBER IS
BEGIN
  RETURN api_pkg.ping;
END call_ping;
/
