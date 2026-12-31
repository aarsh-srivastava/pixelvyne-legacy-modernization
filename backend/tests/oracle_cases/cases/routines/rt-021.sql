-- id: rt-021
-- category: routines
-- title: Query over a database link
-- why: A database link is a D5 review feature.
-- expect function:legacy.remote_count: stop
CREATE OR REPLACE FUNCTION remote_count RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM orders@sales_link;
  RETURN v;
END remote_count;
/
