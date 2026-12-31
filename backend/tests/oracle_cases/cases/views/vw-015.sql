-- id: vw-015
-- category: views
-- title: CREATE FORCE VIEW over a missing table
-- why: FORCE creates the view even though its table does not exist; the parser does not find FORCE views (known
-- why: defect, listed in pull request #55). It must at least not pass.
-- uncertain: known defect: may not be discovered
-- expect view:legacy.future_v: not_pass
CREATE OR REPLACE FORCE VIEW future_v AS
  SELECT id FROM not_yet_created;
