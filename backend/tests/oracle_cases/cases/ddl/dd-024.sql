-- id: dd-024
-- category: ddl
-- title: Sequence with ORDER and CACHE
-- why: CACHE 50 and ORDER affect performance and RAC ordering, not single-session values.
-- expect sequence:legacy.cached_seq: pass
-- file: 01_tables.sql
CREATE SEQUENCE cached_seq START WITH 1 INCREMENT BY 1 CACHE 50 ORDER;
