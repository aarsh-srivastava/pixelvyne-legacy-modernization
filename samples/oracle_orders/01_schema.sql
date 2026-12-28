-- PixelVyne sample legacy system 2: "Orders & Inventory" (Oracle)
-- File 1 of 6: tables and sequences. Plain SQL, each statement ends with ';'.
-- backend/tests/test_orders_sample_demo.py runs this sample through the demo pipeline; EXPECTED.md
-- says what each object must end as, and why.

-- Two-level-plus category tree, read with CONNECT BY (category_tree view).
CREATE TABLE product_categories (
  category_id    NUMBER(4)     PRIMARY KEY,
  parent_id      NUMBER(4)     REFERENCES product_categories (category_id),
  category_name  VARCHAR2(40)  NOT NULL
);

CREATE TABLE products (
  product_id     NUMBER(6)     PRIMARY KEY,
  sku            CHAR(10)      NOT NULL UNIQUE,     -- CHAR(n): values are blank-padded to 10
  category_id    NUMBER(4)     NOT NULL REFERENCES product_categories (category_id),
  product_name   VARCHAR2(60)  NOT NULL,
  unit_price     NUMBER(10,2)  NOT NULL,
  status         CHAR(1)       DEFAULT 'A' NOT NULL -- 'A' active | 'D' discontinued
);

CREATE TABLE customers (
  customer_id    NUMBER(6)     PRIMARY KEY,
  customer_name  VARCHAR2(60)  NOT NULL,
  tier           CHAR(1),                           -- 'G' | 'S' | other | NULL = not assigned
  credit_limit   NUMBER(12,2)
);

CREATE TABLE orders (
  order_id        NUMBER(8)     PRIMARY KEY,
  customer_id     NUMBER(6)     NOT NULL REFERENCES customers (customer_id),
  order_date      DATE          NOT NULL,
  status          VARCHAR2(10),                     -- NULL = draft
  ship_warehouse  CHAR(3)       NOT NULL,
  promo_code      VARCHAR2(10)
);

-- Composite primary key.
CREATE TABLE order_lines (
  order_id      NUMBER(8)     NOT NULL REFERENCES orders (order_id),
  line_no       NUMBER(3)     NOT NULL,
  product_id    NUMBER(6)     NOT NULL REFERENCES products (product_id),
  qty           NUMBER(6)     NOT NULL,
  unit_price    NUMBER(10,2),                       -- NULL on insert: filled by order_lines_price_trg
  discount_pct  NUMBER(5,2),                        -- NULL = no discount (0 is a real discount of 0%)
  CONSTRAINT order_lines_pk PRIMARY KEY (order_id, line_no)
);

-- Composite primary key; stock per warehouse and product.
CREATE TABLE inventory (
  warehouse_code  CHAR(3)       NOT NULL,
  product_id      NUMBER(6)     NOT NULL REFERENCES products (product_id),
  qty_on_hand     NUMBER(8)     NOT NULL,
  reorder_level   NUMBER(8)     DEFAULT 0 NOT NULL,
  last_counted    DATE,
  CONSTRAINT inventory_pk PRIMARY KEY (warehouse_code, product_id)
);

-- Staging table: a physical stock count, merged into inventory by sync_inventory_count.
CREATE TABLE inventory_counts (
  warehouse_code  CHAR(3)       NOT NULL,
  product_id      NUMBER(6)     NOT NULL,
  counted_qty     NUMBER(8)     NOT NULL,
  counted_on      DATE          NOT NULL,
  CONSTRAINT inventory_counts_pk PRIMARY KEY (warehouse_code, product_id)
);

-- moved_on has no DEFAULT SYSDATE: a non-literal default stops the whole run at the prepared-target
-- check (EXPECTED.md, finding ORD-F1), so reserve_order sets it explicitly.
CREATE TABLE stock_movements (
  movement_id     NUMBER        PRIMARY KEY,        -- from movement_seq, which counts DOWN
  warehouse_code  CHAR(3)       NOT NULL,
  product_id      NUMBER(6)     NOT NULL,
  qty_delta       NUMBER(8)     NOT NULL,
  reason          VARCHAR2(20)  NOT NULL,
  order_id        NUMBER(8),
  moved_on        DATE          NOT NULL           -- set by reserve_order (SYSDATE)
);

-- Descending sequence. The seed data already holds movements 900000 and 899999,
-- so the next value handed out is 899998, then 899997, ...
CREATE SEQUENCE movement_seq
  START WITH 899998
  INCREMENT BY -1
  MAXVALUE 900000
  MINVALUE 1
  NOCYCLE
  CACHE 20;
