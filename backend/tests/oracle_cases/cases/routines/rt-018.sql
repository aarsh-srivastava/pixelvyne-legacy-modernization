-- id: rt-018
-- category: routines
-- title: INSERT with a sequence NEXTVAL
-- why: The procedure inserts a log row keyed by log_seq.NEXTVAL. The first value of a new sequence is 1; logged_at
-- why: holds the clock and is left out of the comparison.
-- expect procedure:legacy.log_event: pass
-- expect table:legacy.event_log: pass
-- expect sequence:legacy.log_seq: pass
-- dep: procedure:legacy.log_event -> table:legacy.event_log
-- dep: procedure:legacy.log_event -> sequence:legacy.log_seq
-- test: {"id": "rt-018-a", "object": "procedure:legacy.log_event", "inputs": {"p_text": "start"}, "oracle": {"table_diffs": [{"table": "event_log", "inserted": [{"log_id": 1, "msg": "start", "logged_at": null}]}]}, "masked": {"event_log": ["logged_at"]}}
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
