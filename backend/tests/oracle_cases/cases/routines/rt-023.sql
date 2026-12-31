-- id: rt-023
-- category: routines
-- title: The same function defined in two files
-- why: Two definitions of the same object are a duplicate (G1): the upload is refused before analysis.
-- input: refused
-- file: a.sql
CREATE OR REPLACE FUNCTION one RETURN NUMBER IS
BEGIN
  RETURN 1;
END one;
/
-- file: b.sql
CREATE OR REPLACE FUNCTION one RETURN NUMBER IS
BEGIN
  RETURN 2;
END one;
/
