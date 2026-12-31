-- id: dd-003
-- category: ddl
-- title: Named table-level CHECK constraint
-- why: A named CHECK with two columns (start_on <= end_on): the planner creates it and the target check compares it
-- why: (#80).
-- expect table:legacy.booking: pass
-- file: 01_tables.sql
CREATE TABLE booking (
  booking_id NUMBER(8) PRIMARY KEY,
  start_on   DATE,
  end_on     DATE,
  CONSTRAINT booking_dates_chk CHECK (start_on <= end_on)
);
