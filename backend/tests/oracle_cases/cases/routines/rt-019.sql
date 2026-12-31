-- id: rt-019
-- category: routines
-- title: COMMIT inside a procedure
-- why: Transaction control is a D5 review feature: never converted automatically.
-- expect procedure:legacy.purge_old: stop
-- expect table:legacy.event_log: pass
-- route procedure:legacy.purge_old: review
-- file: 01_tables.sql
CREATE TABLE event_log (
  log_id NUMBER(10) PRIMARY KEY,
  msg VARCHAR2(200),
  logged_at DATE
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE purge_old(p_days IN NUMBER) IS
BEGIN
  DELETE FROM event_log WHERE logged_at < SYSDATE - p_days;
  COMMIT;
END purge_old;
/
