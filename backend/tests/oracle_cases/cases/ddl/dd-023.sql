-- id: dd-023
-- category: ddl
-- title: Descending sequence
-- why: INCREMENT BY -1 START WITH 1000 counts down; Oracle's default MINVALUE for a descending sequence is -(10^27
-- why: - 1), and MAXVALUE is -1, which START WITH 1000 exceeds; Oracle requires MAXVALUE here (ORA-04008
-- why: otherwise). The DDL declares MAXVALUE 1000.
-- expect sequence:legacy.countdown_seq: pass
-- file: 01_tables.sql
CREATE SEQUENCE countdown_seq START WITH 1000 INCREMENT BY -1 MAXVALUE 1000;
