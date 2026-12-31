-- id: dn-062
-- category: dates_numbers
-- title: CHAR column compared with a VARCHAR2 parameter
-- why: Oracle compares CHAR with VARCHAR2 without blank-padding ('AB ' <> 'AB'); PostgreSQL ignores trailing blanks
-- why: of char(n). The product reports CHAR_PADDING for review (F2).
-- expect function:legacy.find_grade: stop
-- expect table:legacy.grade_band: pass
-- file: 01_tables.sql
CREATE TABLE grade_band (
  band_id NUMBER(4) PRIMARY KEY,
  code    CHAR(5)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION find_grade(p_code IN VARCHAR2) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM grade_band g WHERE g.code = p_code;
  RETURN v;
END find_grade;
/
