-- id: tg-020
-- category: triggers
-- title: Database event trigger AFTER LOGON
-- why: A system trigger (AFTER LOGON ON DATABASE) has no table and no PostgreSQL equivalent: must not be converted.
-- uncertain: whether the parser discovers a system trigger as an object
-- expect trigger:legacy.logon_audit: stop
-- expect table:legacy.change_log: pass
-- file: 01_tables.sql
CREATE TABLE change_log (
  log_id NUMBER(10) PRIMARY KEY,
  what   VARCHAR2(40)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER logon_audit
AFTER LOGON ON DATABASE
BEGIN
  INSERT INTO change_log (log_id, what) VALUES (1, 'logon');
END;
/
