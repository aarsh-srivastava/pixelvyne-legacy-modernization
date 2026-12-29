-- Hand-written PostgreSQL target for samples/oracle_orders/01_schema.sql (demonstration only).
-- It stands in for schema migration (M3), which does not create the target yet: the same tables,
-- columns, keys and sequence, with NUMBER -> numeric, VARCHAR2 -> varchar, CHAR(n) -> char(n) and
-- Oracle DATE (it has a time part) -> timestamp(0). The run's prepared-target check compares these
-- tables with the Oracle DDL, so a drift here stops the run instead of passing it.

CREATE TABLE product_categories (
  category_id    numeric(4)    PRIMARY KEY,
  parent_id      numeric(4)    REFERENCES product_categories (category_id),
  category_name  varchar(40)   NOT NULL
);

CREATE TABLE products (
  product_id     numeric(6)    PRIMARY KEY,
  sku            char(10)      NOT NULL UNIQUE,
  category_id    numeric(4)    NOT NULL REFERENCES product_categories (category_id),
  product_name   varchar(60)   NOT NULL,
  unit_price     numeric(10,2) NOT NULL,
  status         char(1)       DEFAULT 'A' NOT NULL
);

CREATE TABLE customers (
  customer_id    numeric(6)    PRIMARY KEY,
  customer_name  varchar(60)   NOT NULL,
  tier           char(1),
  credit_limit   numeric(12,2)
);

CREATE TABLE orders (
  order_id        numeric(8)   PRIMARY KEY,
  customer_id     numeric(6)   NOT NULL REFERENCES customers (customer_id),
  order_date      timestamp(0) NOT NULL,
  status          varchar(10),
  ship_warehouse  char(3)      NOT NULL,
  promo_code      varchar(10)
);

CREATE TABLE order_lines (
  order_id      numeric(8)     NOT NULL REFERENCES orders (order_id),
  line_no       numeric(3)     NOT NULL,
  product_id    numeric(6)     NOT NULL REFERENCES products (product_id),
  qty           numeric(6)     NOT NULL,
  unit_price    numeric(10,2),
  discount_pct  numeric(5,2),
  CONSTRAINT order_lines_pk PRIMARY KEY (order_id, line_no)
);

CREATE TABLE inventory (
  warehouse_code  char(3)      NOT NULL,
  product_id      numeric(6)   NOT NULL REFERENCES products (product_id),
  qty_on_hand     numeric(8)   NOT NULL,
  reorder_level   numeric(8)   DEFAULT 0 NOT NULL,
  last_counted    timestamp(0),
  CONSTRAINT inventory_pk PRIMARY KEY (warehouse_code, product_id)
);

CREATE TABLE inventory_counts (
  warehouse_code  char(3)      NOT NULL,
  product_id      numeric(6)   NOT NULL,
  counted_qty     numeric(8)   NOT NULL,
  counted_on      timestamp(0) NOT NULL,
  CONSTRAINT inventory_counts_pk PRIMARY KEY (warehouse_code, product_id)
);

CREATE TABLE stock_movements (
  movement_id     numeric      PRIMARY KEY,
  warehouse_code  char(3)      NOT NULL,
  product_id      numeric(6)   NOT NULL,
  qty_delta       numeric(8)   NOT NULL,
  reason          varchar(20)  NOT NULL,
  order_id        numeric(8),
  moved_on        timestamp(0) DEFAULT date_trunc('second', LOCALTIMESTAMP)
);

-- Descending, as in Oracle: the next value handed out is 899998.
CREATE SEQUENCE movement_seq START WITH 899998 INCREMENT BY -1 MINVALUE 1 MAXVALUE 900000 NO CYCLE CACHE 20;
