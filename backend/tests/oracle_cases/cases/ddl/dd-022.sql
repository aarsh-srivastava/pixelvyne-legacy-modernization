-- id: dd-022
-- category: ddl
-- title: Sequence with Oracle's defaults
-- why: CREATE SEQUENCE plain_seq: START WITH 1, INCREMENT BY 1, NOCYCLE, MAXVALUE 10^28-1 (not declared, so not
-- why: compared).
-- expect sequence:legacy.plain_seq: pass
-- file: 01_tables.sql
CREATE SEQUENCE plain_seq;
