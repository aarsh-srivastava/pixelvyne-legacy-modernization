-- id: dd-029
-- category: ddl
-- title: XMLTYPE column
-- why: XMLTYPE has no rule: the planner refuses the table and the run does not start.
-- run: not_run
-- expect table:legacy.xml_doc: stop
-- file: 01_tables.sql
CREATE TABLE xml_doc (
  doc_id NUMBER(8) PRIMARY KEY,
  body   XMLTYPE
);
