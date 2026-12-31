-- id: rt-020
-- category: routines
-- title: Autonomous transaction logger
-- why: PRAGMA AUTONOMOUS_TRANSACTION has no PostgreSQL equivalent: D5 review.
-- expect procedure:legacy.audit_note: stop
-- expect table:legacy.event_log: pass
-- file: 01_tables.sql
CREATE TABLE event_log (
  log_id NUMBER(10) PRIMARY KEY,
  msg VARCHAR2(200),
  logged_at DATE
);
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE audit_note(p_text IN VARCHAR2) IS
  PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN
  INSERT INTO event_log (log_id, msg, logged_at) VALUES (1, p_text, SYSDATE);
  COMMIT;
END audit_note;
/
