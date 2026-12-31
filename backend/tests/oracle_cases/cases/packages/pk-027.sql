-- id: pk-027
-- category: packages
-- title: Package constant of DATE type built with a literal
-- why: c_cutover CONSTANT DATE := DATE '2024-04-01' is a literal constant; after_cutover(2024-05-01) = 1.
-- expect package:legacy.cut_pkg: stop
-- expect function:legacy.cut_pkg.after_cutover: pass
-- test: {"id": "pk-027-a", "object": "function:legacy.cut_pkg.after_cutover", "inputs": {"p_d": {"$ts": "2024-05-01T00:00:00"}}, "oracle": {"return": 1}}
-- test: {"id": "pk-027-b", "object": "function:legacy.cut_pkg.after_cutover", "inputs": {"p_d": {"$ts": "2024-03-31T23:59:59"}}, "oracle": {"return": 0}}
CREATE OR REPLACE PACKAGE cut_pkg AS
  FUNCTION after_cutover(p_d IN DATE) RETURN NUMBER;
END cut_pkg;
/
CREATE OR REPLACE PACKAGE BODY cut_pkg AS
  c_cutover CONSTANT DATE := DATE '2024-04-01';
  FUNCTION after_cutover(p_d IN DATE) RETURN NUMBER IS
  BEGIN
    IF p_d >= c_cutover THEN
      RETURN 1;
    END IF;
    RETURN 0;
  END after_cutover;
END cut_pkg;
/
