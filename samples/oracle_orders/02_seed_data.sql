-- File 2 of 6: seed data. Every row below exists to exercise a specific behaviour;
-- see EXPECTED.md before changing any value.

-- Categories are inserted out of alphabetical order on purpose: the category_tree
-- view must sort siblings by name (ORDER SIBLINGS BY), not by insert order.
-- category_id, parent_id, category_name
INSERT INTO product_categories VALUES (9,  NULL, 'Clearance');        -- second root
INSERT INTO product_categories VALUES (1,  NULL, 'All Products');
INSERT INTO product_categories VALUES (3,  1,    'Home');
INSERT INTO product_categories VALUES (2,  1,    'Electronics');
INSERT INTO product_categories VALUES (4,  2,    'Phones');
INSERT INTO product_categories VALUES (5,  2,    'Laptops');
INSERT INTO product_categories VALUES (6,  3,    'Kitchen');
INSERT INTO product_categories VALUES (7,  3,    'Furniture');        -- leaf with no products
INSERT INTO product_categories VALUES (8,  4,    'Phone Cases');      -- depth 4
INSERT INTO product_categories VALUES (10, 9,    'Refurbished');

-- product_id, sku (CHAR(10): 7 characters + 3 blanks of padding), category_id, product_name, unit_price, status
INSERT INTO products VALUES (201, 'PH-1001', 4,  'Aurora Phone',     24999.00, 'A');
INSERT INTO products VALUES (202, 'PH-1002', 4,  'Nimbus Phone',     18999.50, 'A');
INSERT INTO products VALUES (203, 'LP-2001', 5,  'Zephyr Laptop',    65999.00, 'A');
INSERT INTO products VALUES (204, 'KT-3001', 6,  'Chef Knife Set',    2499.99, 'A');
INSERT INTO products VALUES (205, 'KT-3002', 6,  'Steel Kettle',      1299.00, 'A');
INSERT INTO products VALUES (206, 'PC-4001', 8,  'Clear Phone Case',   499.00, 'D');
INSERT INTO products VALUES (207, 'RF-9001', 10, 'Refurb Tablet',     9999.00, 'A');

-- customer_id, customer_name, tier, credit_limit
INSERT INTO customers VALUES (301, 'Kavya Traders', 'G',  500000);
INSERT INTO customers VALUES (302, 'Mohan Stores',  'S',  200000);
INSERT INTO customers VALUES (303, 'Lata Retail',   NULL, 50000);    -- no tier: DECODE NULL trap
INSERT INTO customers VALUES (304, 'Ravi Mart',     'B',  25000);    -- tier with no label: default branch

-- order_id, customer_id, order_date, status, ship_warehouse, promo_code
INSERT INTO orders VALUES (5001, 301, DATE '2026-10-01', 'SHIPPED',   'BLR', 'DIWALI10');
INSERT INTO orders VALUES (5002, 301, DATE '2026-10-05', 'NEW',       'BLR', NULL);
INSERT INTO orders VALUES (5003, 302, DATE '2026-10-07', 'NEW',       'DEL', '');      -- '' is NULL in Oracle
INSERT INTO orders VALUES (5004, 303, DATE '2026-10-09', NULL,        'DEL', NULL);    -- draft: NULL status
INSERT INTO orders VALUES (5005, 304, DATE '2026-10-11', 'CANCELLED', 'DEL', NULL);

-- order_id, line_no, product_id, qty, unit_price, discount_pct
INSERT INTO order_lines VALUES (5001, 1, 201, 1, 24999.00, 10);
INSERT INTO order_lines VALUES (5001, 2, 206, 2,   499.00, NULL);
INSERT INTO order_lines VALUES (5002, 1, 203, 1, 65999.00, NULL);
INSERT INTO order_lines VALUES (5002, 2, 204, 3,  2499.99, 5);
INSERT INTO order_lines VALUES (5003, 1, 202, 2, 18999.50, NULL);
INSERT INTO order_lines VALUES (5003, 2, 205, 1,  1299.00, 0);     -- 0% is "has a discount" for NVL2
INSERT INTO order_lines VALUES (5004, 1, 205, 3,  1299.00, 12.5);  -- 3409.875: rounds half up
INSERT INTO order_lines VALUES (5005, 1, 207, 1,  9999.00, NULL);

-- warehouse_code, product_id, qty_on_hand, reorder_level, last_counted
INSERT INTO inventory VALUES ('BLR', 201, 10, 5, DATE '2026-09-30');
INSERT INTO inventory VALUES ('BLR', 203,  2, 1, DATE '2026-09-30');
INSERT INTO inventory VALUES ('BLR', 204,  5, 2, DATE '2026-09-30');
INSERT INTO inventory VALUES ('BLR', 206,  3, 0, DATE '2026-09-30');
INSERT INTO inventory VALUES ('DEL', 202,  1, 2, DATE '2026-09-30');  -- less than order 5003 needs
INSERT INTO inventory VALUES ('DEL', 205, 20, 5, DATE '2026-09-30');
INSERT INTO inventory VALUES ('DEL', 207,  1, 0, DATE '2026-09-30');

-- A stock count waiting to be merged. warehouse_code, product_id, counted_qty, counted_on
INSERT INTO inventory_counts VALUES ('BLR', 201, 8, DATE '2026-10-15');  -- matched: 10 -> 8
INSERT INTO inventory_counts VALUES ('BLR', 206, 0, DATE '2026-10-15');  -- matched: 3 -> 0, then deleted
INSERT INTO inventory_counts VALUES ('BLR', 205, 6, DATE '2026-10-15');  -- not matched: inserted
INSERT INTO inventory_counts VALUES ('BLR', 202, 0, DATE '2026-10-15');  -- not matched, 0: NOT inserted
INSERT INTO inventory_counts VALUES ('DEL', 202, 5, DATE '2026-10-16');  -- other warehouse

-- Earlier movements, numbered by the descending sequence before it was re-created at 899998.
-- movement_id, warehouse_code, product_id, qty_delta, reason, order_id, moved_on
INSERT INTO stock_movements VALUES (900000, 'BLR', 201, -1, 'RESERVE', 5001, DATE '2026-10-01');
INSERT INTO stock_movements VALUES (899999, 'BLR', 206, -2, 'RESERVE', 5001, DATE '2026-10-01');

COMMIT;
