-- id: rt-018
-- category: routines
-- title: INSERT with a sequence NEXTVAL
-- why: The procedure inserts a log row keyed by log_seq.NEXTVAL. The sequence value is not rolled back in Oracle,
-- why: so no exact test is written; the conversion is supported (sequence rule).
-- expect procedure:legacy.log_event: convert
-- expect table:legacy.event_log: pass
-- expect sequence:legacy.log_seq: pass
-- dep: procedure:legacy.log_event -> table:legacy.event_log
-- dep: procedure:legacy.log_event -> sequence:legacy.log_seq
-- file: 01_tables.sql
CREATE TABLE event_log (
  log_id    NUMBER(10) PRIMARY KEY,
  msg       VARCHAR2(200),
  logged_at DATE
);
CREATE SEQUENCE log_seq START WITH 1 INCREMENT BY 1;
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE log_event(p_text IN VARCHAR2) IS
BEGIN
  INSERT INTO event_log (log_id, msg, logged_at) VALUES (log_seq.NEXTVAL, p_text, SYSDATE);
END log_event;
/
