-- id: dd-025
-- category: ddl
-- title: Table with COMMENT ON statements
-- why: COMMENT ON TABLE / COLUMN adds documentation only.
-- expect table:legacy.documented: pass
-- file: 01_tables.sql
CREATE TABLE documented (
  doc_id NUMBER(8) PRIMARY KEY,
  title  VARCHAR2(80)
);
COMMENT ON TABLE documented IS 'Documents';
COMMENT ON COLUMN documented.title IS 'Title shown to users';
