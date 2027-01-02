-- id: dd-020
-- category: ddl
-- title: Range-partitioned table
-- why: PARTITION BY RANGE changes storage, not the rows a query sees; columns and key are ordinary.
-- expect table:legacy.sales_hist: pass
-- file: 01_tables.sql
CREATE TABLE sales_hist (
  sale_id NUMBER(10) PRIMARY KEY,
  sold_on DATE,
  amount  NUMBER(12,2)
)
PARTITION BY RANGE (sold_on) (
  PARTITION p2023 VALUES LESS THAN (DATE '2024-01-01'),
  PARTITION pmax  VALUES LESS THAN (MAXVALUE)
);
