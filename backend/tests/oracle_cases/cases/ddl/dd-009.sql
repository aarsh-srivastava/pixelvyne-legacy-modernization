-- id: dd-009
-- category: ddl
-- title: LONG column
-- why: LONG is character data (up to 2 GB of text, deprecated). Only a character type such as text holds its
-- why: values; any other target type changes the data. The planner makes it text and the check wants text (#77).
-- expect table:legacy.old_note: pass
-- file: 01_tables.sql
CREATE TABLE old_note (
  note_id NUMBER(8) PRIMARY KEY,
  body    LONG
);
