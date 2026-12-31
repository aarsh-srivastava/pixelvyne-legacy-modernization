-- id: qn-008
-- category: quoted_names
-- title: Columns "Name" and NAME in one table
-- why: Oracle keeps "Name" and NAME as two columns; folding merges them into one (a known defect in the known-
-- why: defect list proposed in pull request #55). The table must not pass.
-- expect table:legacy.contact: not_pass
-- file: 01_tables.sql
CREATE TABLE contact (
  contact_id NUMBER(8) PRIMARY KEY,
  "Name"     VARCHAR2(40),
  name       VARCHAR2(40)
);
