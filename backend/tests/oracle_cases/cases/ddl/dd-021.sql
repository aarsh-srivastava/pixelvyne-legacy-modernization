-- id: dd-021
-- category: ddl
-- title: Sequence with START WITH, INCREMENT BY and CYCLE
-- why: START WITH, INCREMENT BY, MINVALUE, MAXVALUE and CYCLE are compared by the prepared-target check.
-- expect sequence:legacy.ring_seq: pass
-- file: 01_tables.sql
CREATE SEQUENCE ring_seq START WITH 5 INCREMENT BY 5 MINVALUE 5 MAXVALUE 100 CYCLE NOCACHE;
