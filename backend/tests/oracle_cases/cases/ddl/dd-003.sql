-- id: dd-003
-- category: ddl
-- title: Named table-level CHECK constraint
-- why: A named CHECK with two columns (start_on <= end_on): not created by the planner and not compared, so the
-- why: table must not pass.
-- expect table:legacy.booking: not_pass
-- file: 01_tables.sql
CREATE TABLE booking (
  booking_id NUMBER(8) PRIMARY KEY,
  start_on   DATE,
  end_on     DATE,
  CONSTRAINT booking_dates_chk CHECK (start_on <= end_on)
);
